"""Where a value comes from (3.11; T3.13c, #919): four of its five rules. The fifth, the
printed line, is T3.13d's. The decisions named are #919's."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from nexusbt.config import DEFAULTS, Config, _load_layers, _manifest_settings, load_config
from nexusbt.config._places import BY_MARKET, Place
from nexusbt.contracts import ConfigError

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
    for key in ("account.initial_margin", "costs.provisional_bps", "rounding.KR"):
        assert found["config"][key] == {"value": "<rules pack>", "place": "default"}


def test_manifest_masks_what_would_show_this_machine(
    toml: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 11: the manifest may be handed to someone else (5.9.2)."""
    machine = "/home/someone/data/demo"
    path = toml(f'[data]\npath = "{machine}"\n[runs]\ndir = "runs"\n')
    config = _manifest_settings(run(path))["config"]
    assert config["data.path"] == {"value": "<local path>", "place": "nexusbt.toml"}
    assert config["runs.dir"] == {"value": "runs", "place": "nexusbt.toml"}  # the default
    assert config["data.root"] == {"value": None, "place": "default"}  # empty
    assert config["costs.table"] == {"value": "default", "place": "default"}
    assert config["project.name"] == {"value": "<folder name>", "place": "default"}

    keys = {"data": ["path"], "runs": ["dir"], "live": ["book_dir", "orders_dir"],
            "costs": ["table", "provisional_table"]}  # fmt: skip
    # a relative path too, which can hold a person's name
    every = {t: dict.fromkeys(names, "../someone/x") for t, names in keys.items()}
    every["data"]["snapshot"] = machine
    every["benchmarks"] = {"KR": "~/someone/series.csv"}
    shown = _manifest_settings(run(None, (CLI, every | {"project": {"name": "mine"}})))
    for table, names in every.items():
        for name in names:
            assert shown["config"][f"{table}.{name}"]["value"] == "<local path>", name
    assert shown["config"]["project.name"] == {"value": "mine", "place": "CLI"}
    assert "someone" not in json.dumps(shown)

    # Decision 13: a data file's name too, and a code with a slash, which cannot be told apart
    for series in ("someone_series.csv", "SOMEONE.PARQUET", "BRK/B", "..\\someone"):
        written = _manifest_settings(run(None, (CLI, {"benchmarks": {"KR": series}})))
        assert written["config"]["benchmarks.KR"]["value"] == "<local path>", series

    plain = {"data": {"snapshot": "20261027-143144"}, "benchmarks": {"KR": "KR:T00001"}}
    kept = _manifest_settings(run(None, (CLI, plain)))["config"]
    assert kept["data.snapshot"]["value"] == "20261027-143144"
    assert kept["benchmarks.KR"]["value"] == "KR:T00001"

    # a data root from the environment is at the default's place, and still this machine's
    (snapshot := tmp_path / "root" / "one").mkdir(parents=True)
    (snapshot / "tds.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("NEXUSBT_DATA_ROOT", str(tmp_path / "root"))
    found = _manifest_settings(run(None))
    assert found["config"]["data.root"] == {"value": "<local path>", "place": "default"}
    assert str(tmp_path) not in json.dumps(found)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT")

    # compared before masking: another path is an override, both masked; the same one is not
    file = toml('[runs]\ndir = "/home/someone/a"\n')
    moved = _manifest_settings(run(file, (CLI, {"runs": {"dir": "/home/someone/b"}})))
    assert moved["config_overrides"] == [
        {"key": "runs.dir", "value": "<local path>", "place": "CLI",
         "replaced": [{"value": "<local path>", "place": "nexusbt.toml"}]}
    ]  # fmt: skip
    assert replaced(run(file, (CLI, {"runs": {"dir": "/home/someone/a"}}))) == {}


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

    # three places, the farthest already the applied value: only the one between was replaced
    back = run(
        toml("[defaults]\ncapital = 100\n"),
        (BACKTEST, {"defaults": {"capital": 100}}),
        strategy={"defaults": {"capital": 200}},
    )
    assert replaced(back) == {"defaults.capital": [(200, "strategy")]}
