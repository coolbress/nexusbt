"""What a backtest reads and refuses before its run starts (T3.13c, #919). The decisions
named are #919's."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import shutil
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.api import _record
from nexusbt.api._prepare import _KEYS, _TABLES, Prepared, _sleeve, prepare
from nexusbt.config import SCHEMA, _load_layers
from nexusbt.config._places import Place
from nexusbt.contracts import CapabilityError, ConfigError
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_snapshot(
        tmp_path_factory.mktemp("prepare") / "data", preset="small", markets=("KR",), n_kr=4,
        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29),
    )  # fmt: skip


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "nexusbt.toml").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    return tmp_path


def daily(signal: Any = nx.Price.close.latest) -> nx.Strategy:
    return nx.Strategy(
        universe=nx.universe("KR"), signal=signal,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip


def week(root: Path, **settings: Any) -> dict[str, dict[str, Any]]:
    """`backtest()`'s settings for a week; `settings` are keys of `[defaults]`."""
    days = {"start": "2019-01-07", "end": "2019-01-11"}
    return {"defaults": days | settings, "data": {"path": str(root)}}


def prepared(root: Path, params: Mapping[str, Any] | None = None, **settings: Any) -> Prepared:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore")  # a weekend's E9s before its E16
        return prepare(daily(), week(root, **settings), params or {})


def test_a_backtest_is_prepared_with_its_market_and_manifest_fields(
    package: Path, project: Path
) -> None:
    got = prepared(package, params={"n": 3})
    assert (got.market, got.capital, got.pack["pack"]["minor_unit"]) == ("KR", 1_000_000_000, 0)
    assert got.snapshot.markets["KR"].rules == "KR@1"
    assert len(got.grid.session_dates) == 5
    assert got.fields["params"] == {"n": 3}
    assert got.fields["config"]["data.path"] == {"value": "<local path>", "place": "backtest()"}
    assert not (project / "runs").exists()


@pytest.mark.parametrize(
    ("given", "toml", "error", "said"),
    [({"start": "2019-01-12", "end": "2019-01-13"}, "", ConfigError, "no KR session"),
     ({"params": {"m": 1}}, "", ConfigError, "m is not a parameter"),
     ({"base_ccy": "USD"}, "", NotImplementedError, "set base_ccy='KRW'"),
     ({"capital": 0.4}, "", NotImplementedError, "less than one minor unit"),
     ({"capital": 1e19}, "", NotImplementedError, r"past 2\*\*53 minor units"),
     ({"capital": -1}, "", ConfigError, "config — argument capital=-1\n"),
     ({"preset": "zipline"}, "", NotImplementedError, "zipline preset"),
     ({}, "[execution]\nrebalance_band = 0.1\n", CapabilityError, r"rebalance_band=0\.1")],
)  # fmt: skip
def test_what_the_settings_and_arguments_refuse(
    package: Path, project: Path, given: dict[str, Any], toml: str,
    error: type[Exception], said: str,
) -> None:  # fmt: skip
    (project / "nexusbt.toml").write_text(toml, encoding="utf-8")
    with pytest.raises(error, match=said):
        prepared(package, **given)


#: Each setting neither applied nor left to the loop's refusal, at a value not its default.
UNAPPLIED = {
    "data.require_profiles": '[data]\nrequire_profiles = ["tds:none@9.9"]\n',
    "universe.exclude": '[universe]\nexclude = ["preferred"]\n',
    "universe.exclude_microcap": "[universe]\nexclude_microcap = true\n",
    "universe.microcap_pct": "[universe]\nmicrocap_pct = 0.3\n",
    "portfolio.anchor_date": '[portfolio]\nanchor_date = "2019-01-02"\n',
    "portfolio.max_missing_decisions": "[portfolio]\nmax_missing_decisions = 2\n",
    "costs.table": '[costs]\ntable = "mine"\n',
    "taxes.currency": '[taxes]\ncurrency = "USD"\n',
    "taxes.pay": '[taxes]\npay = "cash"\n',
    "taxes.pay_month": "[taxes]\npay_month = 3\n",
    "taxes.groups": '[taxes.groups.home]\nmarkets = ["KR"]\ngains_rate = 0.22\n',
    "split.embargo_sessions": "[split]\nembargo_sessions = 5\n",
    "checks.auto_truncation_probe": "[checks]\nauto_truncation_probe = false\n",
    "checks.probes": "[checks]\nprobes = 64\n",
    "checks.seed": "[checks]\nseed = 7\n",
    "checks.start_probe": "[checks]\nstart_probe = true\n",
    "checks.start_probe_shift": "[checks]\nstart_probe_shift = 63\n",
}


@pytest.mark.parametrize("key", sorted(UNAPPLIED))
def test_a_setting_the_backtest_does_not_apply_stops_it(
    package: Path, project: Path, key: str
) -> None:
    """A manifest would record it as applied. (`nx.universe` refuses some of these as the
    strategy is built; here the strategy is built first.)"""
    strategy = daily()
    (project / "nexusbt.toml").write_text(UNAPPLIED[key], encoding="utf-8")
    with pytest.raises(NotImplementedError, match=rf"settings yet: .*{key}"):
        prepare(strategy, week(package), {})


def test_every_setting_is_applied_refused_or_listed_here() -> None:
    """A setting added to a table that is not allowed whole has to be put in one of them."""
    keys = {f"{t}.{k}" for t, table in SCHEMA.items() for k in table if t not in _TABLES}
    assert keys - _KEYS == set(UNAPPLIED)


def test_a_default_written_out_and_a_setting_of_another_command_run(
    package: Path, project: Path
) -> None:
    text = "[universe]\nmicrocap_pct = 0.2\n[evaluate]\nquantiles = 10\n[taxes]\npay_month = 5\n"
    (project / "nexusbt.toml").write_text(text, encoding="utf-8")
    assert prepared(package).market == "KR"


def test_a_market_with_no_rules_pack_never_runs_under_another_markets(
    package: Path, project: Path, tmp_path: Path
) -> None:
    """4.4 step 4, E18: a calendar no pack lists. With `allow_untested` the generic rules
    have no minor unit yet, so it stops too."""
    shutil.copytree(package, other := tmp_path / "other")
    data = json.loads((other / "tds.json").read_text(encoding="utf-8"))
    data["markets"]["KR"]["calendar_id"] = "MYCAL"
    for f in next(d["files"] for d in data["datasets"] if d["name"] == "calendar_sessions"):
        table = pq.read_table(part := other / f["path"])
        at = table.schema.get_field_index("calendar_id")
        ids = pa.array(["MYCAL"] * table.num_rows, table.schema.field(at).type)
        pq.write_table(table.set_column(at, "calendar_id", ids), part)
        f.update(bytes=part.stat().st_size)
    (other / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(other)
    with pytest.raises(CapabilityError, match="no market rules pack for KR"):
        prepared(other)
    allowed = "[markets]\nallow_untested = true\n"
    (project / "nexusbt.toml").write_text(allowed, encoding="utf-8")
    with pytest.raises(NotImplementedError, match="KR under the generic pack"):
        prepared(other)


@nx.factor(window=2, inputs=[nx.Price.close])
def last_close(close: Any) -> Any:
    return close[-1]


@nx.factor(window=2, inputs=[nx.Price.close])
def scaled(close: Any, k: int = 1) -> Any:
    return close[-1] * k


@nx.filter(window=2, inputs=[nx.Price.close])
def priced(close: Any) -> Any:
    return close[-1] > 0


@pytest.mark.parametrize(
    ("signal", "among", "count", "waits"),
    [(nx.Price.close.latest, None, 0, None),
     # one function in two terms is one, found under another term too
     (last_close + last_close.rank() + 1, None, 1, "T6.9"),
     # bound with two values, it is one function still
     (scaled(k=2) + scaled(k=3), None, 1, "T6.9"),
     # one the universe alone calls, beside one of the signal's
     (nx.Price.close.latest, priced, 1, "T6.9"), (last_close, priced, 2, "T6.9")],
)  # fmt: skip
def test_the_run_says_its_user_functions_were_not_probed(
    package: Path, project: Path, signal: Any, among: Any, count: int, waits: str | None
) -> None:
    """#919 Decisions, 34: in `checks` of the manifest, and in `assumptions`."""
    strategy = daily(signal)
    if among is not None:
        strategy = dataclasses.replace(strategy, universe=nx.universe("KR") & among)
    got = prepare(strategy, week(package), {})
    assert got.user_functions == count
    probe = {"run": False, "user_functions": count, "waits_for": waits}
    assert got.fields["checks"] == {"truncation_probe": probe}
    said = _record.assumptions(got.sim, [], user_functions=got.user_functions)
    line = "user functions were not probed for look-ahead: the truncation probe is not built"
    assert [s for s in said if s.startswith(line)] == ([f"{line} yet (T6.9)"] if count else [])


def test_sleeve_weights_that_leave_the_market_nothing_are_refused() -> None:
    """3.11's E16, over the run's one market: the weights were read over the settings'
    universe alone, and a run put all the capital where they put none."""
    two = {"KR": "KRW", "US": "USD"}

    def given(weights: dict[str, float]) -> Any:
        run = [(Place.BACKTEST, {"sleeves": {"weights": weights}})]
        return _load_layers(None, run=run, markets=two)

    for weights in ({"US": 1.0}, {"KR": 0.0, "US": 1.0}):
        with pytest.raises(ConfigError, match="sum to 1, 0 in the universe") as refused:
            _sleeve(given(weights), "KR")
        assert refused.value.layer == f"config — argument sleeves={weights}"
    _sleeve(given({"KR": 0.5, "US": 0.5}), "KR")  # rescaled to the market's whole
