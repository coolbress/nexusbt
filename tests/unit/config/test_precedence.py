"""Where a value comes from (3.11; T3.13c, #919): four of its five rules. The fifth, the
printed line, is T3.13d's. The decisions named are #919's."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import re
import warnings
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

import nexusbt as nx
from nexusbt import api
from nexusbt.api._run import run_backtest
from nexusbt.config import (
    _ARGUMENTS,
    DEFAULTS,
    Config,
    _load_layers,
    _manifest_settings,
    load_config,
)
from nexusbt.config._places import BY_MARKET, Place
from nexusbt.contracts import ConfigError
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit

CLI, BACKTEST = Place.CLI, Place.BACKTEST
KR = {"KR": "KRW"}


@pytest.fixture(autouse=True)
def _no_data_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)


@pytest.fixture
def toml(tmp_path: Path) -> Any:
    def write(text: str) -> Path:
        (path := tmp_path / "nexusbt.toml").write_text(text, encoding="utf-8")
        return path

    return write


def run(path: Path | None, *layers: tuple[Place, Mapping[str, Any]], **more: Any) -> Config:
    return _load_layers(path, run=layers, markets=KR, **more)


def replaced(config: Config) -> dict[str, list[tuple[Any, str]]]:
    found = _manifest_settings(config)["config_overrides"]
    return {o["key"]: [(r["value"], r["place"]) for r in o["replaced"]] for o in found}


def test_override_named_in_details_and_headline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.11's fifth rule, 3.9 rule 9 (#874): a value given in one place and replaced by one
    given in another is named in the details' `overridden` line with both places, and the
    headline's `data` line says how many (`overridden {k}`); with none, the details say
    `overridden   none` and the headline says nothing."""
    (tmp_path / "nexusbt.toml").write_text(
        '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
        "[defaults]\ncapital = 1500000000\n", encoding="utf-8")  # fmt: skip
    monkeypatch.chdir(tmp_path)
    root = make_snapshot(tmp_path / "data", preset="small", markets=("KR",), n_kr=4,
                         start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29))  # fmt: skip
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    window = {"start": "2019-01-07", "end": "2019-01-11"}

    def made(capital: int | None) -> Any:
        given: dict[str, Mapping[str, Any]] = {
            "defaults": window | ({} if capital is None else {"capital": capital}),
            "data": {"path": str(root)},
        }
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return run_backtest(strategy, given, {"n": 3})

    over = made(2_000_000_000)
    (named,) = [x for x in over.details().splitlines() if x.startswith("overridden")]
    assert named == ("overridden   1: defaults.capital 2000000000 (backtest()) over "
                     "1500000000 (nexusbt.toml)")  # fmt: skip
    (data,) = [x for x in str(over).splitlines() if x.startswith("data ")]
    assert " · overridden 1 · lines not built " in data

    none = made(None)  # the file's value alone replaces nothing given elsewhere
    assert "overridden   none" in none.details().splitlines()
    assert "overridden" not in str(none)


def test_closer_place_wins(toml: Any) -> None:
    path = toml('[defaults]\ncapital = 100\n[execution]\nat = "close"\n')
    from_file = run(path)
    assert from_file.values["execution"]["at"] == "close"  # the file over the default
    assert replaced(from_file) == {}  # a default is not a value given

    strategy = {"execution": {"at": "open"}, "defaults": {"capital": 200}}
    by_strategy = run(path, strategy=strategy)
    assert by_strategy.values["defaults"]["capital"] == 200
    both = run(path, (BACKTEST, {"defaults": {"capital": 300}}), strategy=strategy)
    assert both.values["defaults"]["capital"] == 300
    assert both.values["execution"]["at"] == "open"
    assert replaced(both)["defaults.capital"] == [(200, "strategy"), (100, "nexusbt.toml")]

    # load_config's overrides is the command line's place
    given = load_config(path, {"execution": {"at": "open"}})
    assert _manifest_settings(given)["config"]["execution.at"] == {"value": "open", "place": "CLI"}

    # Decision 8: `realistic` chooses no value, so the file's `none` runs
    free = toml('[costs]\nprofile = "none"\n')
    named = run(free, (CLI, {"defaults": {"preset": "realistic"}}))
    assert named.values["costs"]["profile"] == "none"
    assert replaced(named) == {}


def test_manifest_holds_resolved_value_and_place(toml: Any) -> None:
    # Decision 9's example
    path = toml('[execution]\nat = "close"\n')
    found = _manifest_settings(run(path, (BACKTEST, {"execution": {"at": "open"}})))
    assert found["config"]["execution.at"] == {"value": "open", "place": "backtest()"}
    assert found["config_overrides"] == [
        {"key": "execution.at", "value": "open", "place": "backtest()",
         "replaced": [{"value": "close", "place": "nexusbt.toml"}]}
    ]  # fmt: skip
    # every key of 3.11, with one per market for the tables keyed by market
    every = {f"{t}.{k}" for t, keys in DEFAULTS.items() for k in keys}
    assert set(found["config"]) == every | {"benchmarks.KR", "rounding.KR"}
    assert json.loads(json.dumps(found)) == found
    assert found["config"]["defaults.clock"] == {"value": "KR_close", "place": "default"}
    assert found["config"]["dividends.withholding"]["value"] == {"KR": 0.0}
    assert found["config"]["benchmarks.KR"] == {"value": "auto", "place": "default"}

    # Decision 12: what the market's rules pack gives
    for key in ("account.initial_margin", "costs.min_half_spread_bps", "rounding.KR"):
        assert found["config"][key] == {"value": "<rules pack>", "place": "default"}


def test_none_means_not_given(toml: Any) -> None:
    path = toml('[defaults]\ncapital = 100\n[execution]\nat = "close"\n')
    nothing = {"defaults": {"capital": None}, "execution": None}
    for config in (
        run(path, (BACKTEST, nothing), strategy=nothing),
        load_config(path, nothing),
    ):
        assert config.values["defaults"]["capital"] == 100
        place = _manifest_settings(config)["config"]["defaults.capital"]["place"]
        assert (place, replaced(config)) == ("nexusbt.toml", {})
    # None beside a value at the same height is not a second giving
    one = run(None, (CLI, {"defaults": {"capital": None}}), (CLI, {"defaults": {"capital": 5}}))
    assert one.values["defaults"]["capital"] == 5
    # a market's key given None is not given either; a misspelt name is refused even so
    assert replaced(load_config(None, {"benchmarks": {"KR": None}}, markets=KR)) == {}
    for misspelt, said in (
        ({"execution": {"att": None}}, "is not a key"),
        ({"exeuction": None}, "is not a key"),
        ({"benchmarks": {"KRR": None}}, "unknown market KRR"),
        ({"rounding": {"XX": None}}, "unknown market XX"),
    ):
        with pytest.raises(ConfigError, match=said):
            load_config(None, misspelt, markets=KR)
    # None is nothing written: a margin-only key left None on a cash account is no E16
    load_config(None, {"account": {"initial_margin": None}})


def test_a_table_given_in_code_may_be_any_mapping() -> None:
    table = MappingProxyType({"capital": 5, "end": None})
    config = run(None, (BACKTEST, {"defaults": table}), strategy={"defaults": table})
    assert (config.values["defaults"]["capital"], config.values["defaults"]["end"]) == (5, "latest")
    with pytest.raises(ConfigError, match="not a dict"):
        run(None, (BACKTEST, {"defaults": [("capital", 5)]}))


@pytest.mark.parametrize(
    ("given", "argument"),
    [({"defaults": {"capital": -1}}, "capital=-1"),
     ({"split": {"default_segment": "no"}}, "segment='no'"),
     # a rule between two keys, found after the layers are merged
     ({"defaults": {"start": "2021-01-01", "end": "2020-01-01"}}, "end='2020-01-01'"),
     ({"sleeves": {"weights": {"KR": 0.5}}}, "sleeves={'KR': 0.5}")],
)  # fmt: skip
def test_an_error_names_the_argument_that_gave_the_value(
    given: dict[str, Any], argument: str
) -> None:
    """6.6's `argument {name}={value}`, for `backtest()`'s values (left by #992)."""
    with pytest.raises(ConfigError) as refused:
        run(None, (BACKTEST, given))
    assert refused.value.layer == f"config — argument {argument}"
    assert refused.value.parts["where"] == f"argument {argument.split('=')[0]}"


def test_an_error_names_the_place_that_gave_the_value(toml: Any) -> None:
    def layer(path: Path | None, *layers: Any, **more: Any) -> tuple[str, str]:
        with pytest.raises(ConfigError) as refused:
            run(path, *layers, **more)
        return refused.value.layer, refused.value.parts["where"]

    # the strategy's argument
    assert layer(None, strategy={"portfolio": {"tiebreak": "name"}}) == (
        "config — argument tiebreak='name'", "argument tiebreak")  # fmt: skip
    # the command line's and `load_config`'s values have no argument here: as before
    bad = {"defaults": {"capital": -1}}
    told = ("config — argument overrides=[defaults] capital = -1", "overrides [defaults] capital")
    assert layer(None, (CLI, bad)) == told
    with pytest.raises(ConfigError) as refused:
        load_config(overrides=bad)
    assert refused.value.layer == told[0]
    # one value from both places of the run: the one the manifest records names it, the first
    end = {"defaults": {"end": "2020-01-01"}}
    late = {"defaults": {"start": "2021-01-01"}}
    for places, where in (((CLI, BACKTEST), "overrides [defaults] end"),
                          ((BACKTEST, CLI), "argument end")):  # fmt: skip
        assert layer(None, *((p, end) for p in places), strategy=late)[1] == where
    # the file's own key stays the file's, also beside an argument for the other key
    path = toml('[defaults]\nend = "2020-01-01"\n')
    other = layer(path, (BACKTEST, {"defaults": {"start": "2021-01-01"}}))
    assert other[1] == "nexusbt.toml [defaults] end"


def test_each_named_argument_is_one_that_a_signature_has() -> None:
    names = {p: set(inspect.signature(f).parameters) for p, f in (
        (BACKTEST, api.backtest), (Place.STRATEGY, api.top))}  # fmt: skip
    common = {"snapshot", "segment", "start", "end"}  # 3.8's common keywords
    for place, arguments in _ARGUMENTS.items():
        assert set(arguments.values()) <= names[place] | common
        for key in arguments:
            table, name = key.split(".")
            assert name in DEFAULTS[table]


def test_same_key_twice_at_one_height_E16(toml: Any) -> None:  # noqa: N802 - plan T3.13c's name
    # one command line: --start 2020-01-02 --set defaults.start=2019-01-02
    for first, second in ((CLI, CLI), (CLI, BACKTEST)):
        with pytest.raises(ConfigError) as refused:
            run(
                None,
                (first, {"defaults": {"start": "2020-01-02"}}),
                (second, {"defaults": {"start": "2019-01-02"}}),
            )
        text = str(refused.value)
        assert (
            f"[defaults] start is given twice, differently: '2020-01-02' ({first}) and"
            f" '2019-01-02' ({second})" in text
        )
        assert "config — argument defaults.start" in text
        assert "give it once" in text

    # the same value twice is one giving, at the place named first
    twice = run(None, (CLI, {"defaults": {"capital": 5}}), (BACKTEST, {"defaults": {"capital": 5}}))
    assert _manifest_settings(twice)["config"]["defaults.capital"] == {"value": 5, "place": "CLI"}

    # Decision 10: at two heights the same value is not an override; the closer place is named
    path = toml("[defaults]\ncapital = 100000000\n")
    again = run(path, (BACKTEST, {"defaults": {"capital": 100_000_000}}))
    found = _manifest_settings(again)
    assert found["config"]["defaults.capital"] == {"value": 100_000_000, "place": "backtest()"}
    assert found["config_overrides"] == []
    # Decision 14: a number for every market and a table by market, compared market by market
    keys = (("account", "cash_rate_bps"), ("account", "debit_rate_bps"),
            ("execution", "min_trade_value"))  # fmt: skip
    spec = (Path(__file__).parents[3] / "docs/spec/engine-spec-v3.4.md").read_text("utf-8")
    assert BY_MARKET == {  # the keys 3.11's table types so
        f"{t}.{k}" for t, k in re.findall(r"\| `\[(\w+)\] (\w+)` \| float or \{MARKET", spec)
    } == {f"{t}.{k}" for t, k in keys}  # fmt: skip
    for table, key in keys:
        number: dict[str, dict[str, object]] = {table: {key: 5}}
        by_market = {table: {key: {"KR": 5}}}
        margin = 'type = "margin"\n' if key == "debit_rate_bps" else ""  # its one account
        if margin:
            number[table]["type"] = "margin"
        path = toml(f"[{table}]\n{margin}{key} = 5\n")
        assert replaced(run(path, (BACKTEST, by_market))) == {}
        one = run(None, (CLI, number), (BACKTEST, by_market))  # no E16, as first written
        shown = _manifest_settings(one)["config"][f"{table}.{key}"]
        assert shown == {"value": 5, "place": "CLI"}
        assert one.values[table][key] == 5
        # with a second market the table leaves it at the default, 0: another value
        two = {"KR": "KRW", "US": "USD"}
        other = _load_layers(path, run=[(BACKTEST, by_market)], markets=two)
        assert replaced(other) == {f"{table}.{key}": [(5, "nexusbt.toml")]}
        with pytest.raises(ConfigError, match="is given twice, differently"):
            _load_layers(None, run=[(CLI, number), (BACKTEST, by_market)], markets=two)
        # a market left out is that default: the same as writing 0 there
        spelt = {table: number[table] | {key: {"KR": 5, "US": 0}}}
        both = _load_layers(None, run=[(CLI, spelt), (CLI, by_market)], markets=two)
        assert both.values[table][key] == {"KR": 5, "US": 0}  # as first written

    # three places, the farthest already the applied value: only the one between was replaced
    back = run(
        toml("[defaults]\ncapital = 100\n"),
        (BACKTEST, {"defaults": {"capital": 100}}),
        strategy={"defaults": {"capital": 200}},
    )
    assert replaced(back) == {"defaults.capital": [(200, "strategy")]}
