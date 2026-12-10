"""`nx.backtest` (3.8; T3.13c, #919): the series its metrics read, and the run behind it.
The decisions named are #919's."""

from __future__ import annotations

import dataclasses
import datetime as dt
import itertools
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import warnings
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
import nexusbt.contracts as c
import nexusbt_tds
import nexusbt_tds.hash as tds_hash
from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import add_row
from nexusbt.api import _inputs
from nexusbt.api import _orders as orders
from nexusbt.api._backtest import Series, series
from nexusbt.api._headline import _assumed, booked_costs, statutory_said
from nexusbt.api._prepare import prepare
from nexusbt.api._record import masked_text
from nexusbt.api._run import run_backtest
from nexusbt.api._tables import decisions_table
from nexusbt.data import table_value_hash
from nexusbt.data._capabilities import FallbackRecord
from nexusbt.data._limits import _resource
from nexusbt.data._statutory import TABLE
from nexusbt.execution import SimConfig, SimResult, StepResult, simulate
from nexusbt.execution._orders import OrderEvent, Status
from nexusbt.research._metrics import excess_rate
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.actions import resolve
from nexusbt_tds.hash import write_hashes
from uncapped import UNCAPPED, uncapped

pytestmark = pytest.mark.unit

DAYS = tuple(dt.date(2024, 1, d) for d in (2, 3, 4, 5))


def market() -> c.MarketView:
    prices = np.full((len(DAYS), 1), 100.0)
    return c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=DAYS, ts_open=tuple(dt.datetime(2024, 1, d.day, tzinfo=dt.UTC) for d in DAYS),
        first=0, instruments=("X",), lot=np.ones(1, np.int64), open_price=prices,
        close_price=prices, obs_status=np.zeros((len(DAYS), 1), np.int8),
        halted_full_day=None, actions=lambda ts: c.ResolvedActions({}),
    )  # fmt: skip


def targets(decided: dict[dt.date, float]) -> c.TargetFrame:
    """X's final weight at each decision."""
    ids = [f"KR:{day:%Y%m%d}:KR_close" for day in decided]
    rows = [{"session_date": d, "instrument_id": "X", "final_weight": w}
            for d, w in decided.items()]  # fmt: skip
    schema = pa.schema([("session_date", pa.date32()), ("instrument_id", pa.string()),
                        ("final_weight", pa.float64())])  # fmt: skip
    return c.TargetFrame(pa.Table.from_pylist(rows, schema=schema), pa.table({"decision_id": ids}))


def held(qty: int, cash: int, receivable: int = 0, unknown: int = 0) -> StepResult:
    """A session that ends with `qty` X at 100, `cash`, a receivable of known amount and an
    entitlement that turns out `unknown`."""
    state = dataclasses.replace(AccountState.start(1, cash), qty=np.array([qty], np.int64))
    if receivable:
        state = add_row(state, "receivable", kind=0, instrument_idx=0, amount_minor=receivable,
                        pay_session=9, estimated=False, ts_known=0)  # fmt: skip
    if unknown:
        state = add_row(state, "entitlement", instrument_idx=0, qty=1, ts_terms_expected=-1,
                        amount_minor=unknown)  # fmt: skip
    value = cash + qty * 100 + receivable
    return StepResult(state, (), (), value, np.array([100.0]), None)


def run_of(*steps: StepResult) -> SimResult:
    return SimResult(steps[-1].state, tuple(range(len(steps))), steps, ("X",))


def test_series_starts_at_the_first_decision_and_counts_a_receivable_as_cash() -> None:
    # #919 Decisions, 4: NAV 1,000 as X 900, cash 50 and a receivable of 50, target X 90%:
    # nothing is traded, so turnover 0, not the 2.5% that leaving the receivable out gives
    run = run_of(held(0, 1000), held(0, 1000), held(9, 50, receivable=50), held(9, 100))
    decided = targets({DAYS[1]: 0.9, DAYS[2]: 0.9, DAYS[3]: 0.0})
    got = series(run, decided, market())
    assert got.dates == DAYS[1:]  # from the first decision: its NAV is the initial funding
    assert got.nav == (1000, 1000, 1000)
    # cash into X 90% is 0.9; then none; the last session's decision is not run
    assert got.turnovers == pytest.approx((0.9, 0.0))


def test_series_holds_what_an_unknown_amount_turned_out_to_be() -> None:
    # 5.6.9: the report series, `nav_economic`, holds it; the decision's V, and so the
    # weights, do not
    run = run_of(held(0, 1000), held(5, 500, unknown=300), held(5, 500, unknown=300))
    got = series(run, targets({DAYS[0]: 0.5, DAYS[1]: 0.5}), market())
    assert got.nav == (1000, 1300, 1300)
    assert got.turnovers == pytest.approx((0.5, 0.0))


def test_series_of_a_run_that_is_ruined_when_an_unknown_amount_turns_out_0() -> None:
    """G-134 (b)'s shape through `simulate`, with a dividend's amount in the place of the
    case's terminal amount (which `tests/unit/accounting/test_delisting_thin.py` runs through
    the terminal path; this one is the series through `simulate`): 100 X and no cash; a
    dividend of X, ex at session 1, whose amount is not out, and X leaves at session 2 worth
    nothing. At a value of 0 with that still owed the sleeve is not ruined; the amount, 0, is
    public by session 3's start, and then it is ruined. No turnover is taken at 0."""
    days = (*DAYS, dt.date(2024, 1, 8))
    opens = tuple(dt.datetime(2024, 1, d.day, tzinfo=dt.UTC) for d in days)
    early = opens[0] - dt.timedelta(days=30)
    dividend = {"event_id": "D", "instrument_id": "X", "kind": "cash_dividend",
                "ts_effective": opens[1], "ts_announced": early,
                "ts_terms_available": opens[3] - dt.timedelta(hours=1), "status": "effective",
                "revision_of": None, "cash_per_share": 0.0, "pay_date": days[3],
                "pay_date_status": None, "currency": None, "gross_or_net": None,
                "ratio_num": None, "ratio_den": None}  # fmt: skip
    gone = {"delisting_id": "L", "instrument_id": "X", "last_trading_date": days[1],
            "exit_date": days[2], "ref_date": days[1], "ref_price": 100.0,
            "exit_value_status": "observed", "ret_observed": -1.0, "pay_date": None,
            "handled_by_event_id": None}  # fmt: skip
    events = pa.Table.from_pylist([dividend])
    prices = np.full((len(days), 1), 100.0)
    view = dataclasses.replace(
        market(), calendar=days, ts_open=opens, open_price=prices, close_price=prices,
        obs_status=np.zeros((len(days), 1), np.int8), delistings=(gone,),
        actions=lambda ts: c.ResolvedActions(resolve(events, ts).chains),
    )  # fmt: skip
    decided = dataclasses.replace(
        targets(dict.fromkeys(days, 1.0)), coverage=pa.table(
            {"decision_id": [f"KR:{d:%Y%m%d}:KR_close" for d in days]})
    )  # fmt: skip
    shares = np.array([100], np.int64)
    start = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    run = simulate(decided, view, SimConfig(), start, None)
    assert [s.state.ruined for s in run.steps] == [False, False, False, True, True]
    assert run.state.ruined_session == 3
    assert [s.value_minor for s in run.steps] == [10_000, 10_000, 0, 0, 0]
    got = series(run, decided, view)
    # sessions 0 and 1 rebalance X from 100% to 100%; at 0, and ruined, none is a rebalance
    assert got.turnovers == (0.0, 0.0)
    assert got.nav == (10_000, 10_000, 0, 0, 0)


def test_series_stops_at_a_value_below_0_with_a_holding() -> None:
    run = run_of(held(5, -600), held(5, -600))
    with pytest.raises(NotImplementedError, match="at a value of 0 or less"):
        series(run, targets({DAYS[0]: 0.5}), market())


def test_series_takes_no_turnover_for_a_ruined_or_an_empty_sleeve() -> None:
    # below 0 with nothing held, nothing is traded
    empty = run_of(held(0, -100), held(0, -100))
    assert series(empty, targets({DAYS[0]: 0.5}), market()).turnovers == ()
    # ruined: its decision is skipped, whatever its cells hold
    step = held(5, -600)
    gone = dataclasses.replace(step, state=dataclasses.replace(step.state, ruined=True))
    assert series(run_of(gone, gone), targets({DAYS[0]: 0.5}), market()).turnovers == ()


def test_series_is_empty_with_no_decision() -> None:
    assert series(run_of(held(0, 1000)), targets({}), market()) == Series((), (), ())


def four_kr(at: Path, start: dt.date) -> Path:
    """A KR package of four names, `start` to 2019-03-29, its volume above every order here
    (the volume cap is `test_capacity.py`'s and the golden cases')."""
    root = make_snapshot(
        at, preset="small", markets=("KR",), n_kr=4, start=start, end=dt.date(2019, 3, 29)
    )
    uncapped(root)
    return root


@pytest.fixture(scope="module")
def moving(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Moving prices over 2019's first quarter, shared: no test writes to it."""
    return four_kr(tmp_path_factory.mktemp("moving") / "data", dt.date(2019, 1, 1))


@pytest.fixture(scope="module")
def long(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """As `moving`, from 2018: a period of more than a year. Shared: no test writes to it."""
    return four_kr(tmp_path_factory.mktemp("long") / "data", dt.date(2018, 1, 1))


@pytest.fixture(scope="module")
def flat(tmp_path_factory: pytest.TempPathFactory, moving: Path) -> Path:
    """A KR package at 1,000 throughout with no corporate action: NAV moves by bookings."""
    root = shutil.copytree(moving, tmp_path_factory.mktemp("flat") / "data")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    files = {d["name"]: d["files"] for d in data["datasets"]}
    for name in ("bars_1d", "corporate_actions"):
        for f in files[name]:
            table = pq.read_table(part := root / f["path"])
            for column in {"open", "high", "low", "close"} & set(table.column_names):
                at = table.schema.get_field_index(column)
                price = pa.array([1000] * table.num_rows, table.schema.field(at).type)
                table = table.set_column(at, column, price)
            table = table.slice(0, 0) if name == "corporate_actions" else table
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def action(eid: str, kind: str, ex: dt.date, known: dt.datetime, **terms: float) -> Any:
    """A corporate action of the one name, effective at `ex`'s open, `known` when its terms
    become public."""
    return terms | {
        "event_id": eid, "instrument_id": "KR:T00001", "kind": kind, "status": "effective",
        "ex_date": ex, "ts_effective": dt.datetime(ex.year, ex.month, ex.day, tzinfo=dt.UTC),
        "ts_announced": dt.datetime(2019, 1, 2, tzinfo=dt.UTC),
        "ts_terms_available": known}  # fmt: skip


def waiting(at: Path, kind: str, ex: dt.date, *earlier: Any, **terms: float) -> Path:
    """A KR package of one name at 1,000 throughout whose corporate actions are `earlier`
    and one of `kind` at `ex`, its terms public only on 2019-06-01, after any run's end."""
    make_snapshot(at, preset="small", markets=("KR",), n_kr=1,
                  start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29))  # fmt: skip
    uncapped(at)
    data = json.loads((at / "tds.json").read_text(encoding="utf-8"))
    files = {d["name"]: d["files"] for d in data["datasets"]}
    for name in ("bars_1d", "corporate_actions"):
        for k, f in enumerate(files[name]):
            table = pq.read_table(part := at / f["path"])
            for column in {"open", "high", "low", "close"} & set(table.column_names):
                n = table.schema.get_field_index(column)
                price = pa.array([1000] * table.num_rows, table.schema.field(n).type)
                table = table.set_column(n, column, price)
            if name == "corporate_actions":
                late = dt.datetime(2019, 6, 1, tzinfo=dt.UTC)
                rows = [*earlier, action("W2", kind, ex, late, **terms)]
                table = pa.Table.from_pylist(rows if k == 0 else [], schema=table.schema)
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (at / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(at)
    return at


def enter(folder: Path, patch: pytest.MonkeyPatch) -> Path:
    """Makes `folder` the working folder, whose `runs/` the runs go to; one ADV session is
    enough there (`uncapped`)."""
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    family += "".join(f"[execution]\n{k} = {v}\n" for k, v in UNCAPPED.items())
    (folder / "nexusbt.toml").write_text(family, encoding="utf-8")
    patch.chdir(folder)
    patch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    return folder


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return enter(tmp_path, monkeypatch)


@pytest.fixture(scope="module")
def week(flat: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """The first screen and the details of one `backtested(flat)`, for the tests that only
    read them. Both are texts: the run's folder is not the reading test's."""
    with pytest.MonkeyPatch.context() as patch:
        enter(tmp_path_factory.mktemp("week"), patch)
        done = backtested(flat)
        return str(done), done.details()


@nx.factor(window=2, inputs=[nx.Price.close])
def last_close(close: Any) -> Any:
    return close[-1]


def run(root: Path, signal: Any = nx.Price.close.latest, **settings: Any) -> Any:
    """A daily top-2 backtest of a week; `settings` are keys of `[defaults]`."""
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=signal,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    days = {"start": "2019-01-07", "end": "2019-01-11"}
    given = {"defaults": days | settings, "data": {"path": str(root)}, "execution": UNCAPPED}
    with warnings.catch_warnings():  # the package has no data root: E30, `retention`
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        warnings.filterwarnings("ignore", message="(?s).*is not a KR session")  # E9, a Saturday
        return run_backtest(strategy, given, {"n": 3})


def sealed(project: Path) -> list[Path]:
    return [p for p in (project / "runs").iterdir() if p.is_dir()]


def test_the_output_tables_hash_in_the_runs_own_folder_to_the_same_values(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#622: a table of more than one batch has its sorted rows spilled into the run's folder,
    never the system's; the value hashes of the run do not change (batches of 2 rows here)."""

    def values(got: Any) -> dict[str, str]:
        return {f: o["value_sha256"] for f, o in got.manifest["outputs"].items()
                if "value_sha256" in o}  # fmt: skip

    first = values(run(flat))
    assert len(first) == 5  # the five tables
    monkeypatch.setattr(tds_hash, "BATCH_ROWS", 2)
    monkeypatch.setattr(tempfile, "tempdir", str(project / "no-system-folder"))
    assert values(run(flat)) == first
    assert not (project / "no-system-folder").exists()


def test_a_run_returns_its_metrics_and_seals_its_files(flat: Path, project: Path) -> None:
    got = run(flat)
    assert got.metrics["metric"].to_pylist() == [
        "period_return", "cagr", "volatility", "sharpe", "sharpe_se", "max_drawdown", "turnover",
    ]  # fmt: skip
    files = {p.name for p in got.path.iterdir()}
    assert files == {"manifest.json", "metrics.json", "decisions.parquet", "targets.parquet",
                     "orders.parquet", "account_events.parquet", "daily.parquet", "source",
                     "SEALED"}  # fmt: skip
    table = pq.read_table(got.path / "targets.parquet")
    assert (set(table["stage"].to_pylist()), table.num_rows) == ({"risk"}, 15)
    manifest = got.manifest
    assert (manifest["kind"], manifest["params"], manifest["retention"]) == (
        "backtest", {"n": 3}, "unmanaged")  # fmt: skip
    assert manifest["markets"]["KR"]["rules_pack"] == "KR@1"
    assert (manifest["data"]["check_level"], manifest["data"]["tds_version"]) == (
        "manifest", "1.0")  # fmt: skip
    assert manifest["config"]["data.path"] == {"value": "<local path>", "place": "backtest()"}
    assert manifest["outputs"]["targets.parquet"]["value_sha256"]
    assert manifest["checks"]["truncation_probe"]["user_functions"] == 0
    text = (got.path / "manifest.json").read_text(encoding="utf-8")
    text += (got.path / "metrics.json").read_text(encoding="utf-8")
    assert "were not probed" not in text
    written = json.loads((got.path / "metrics.json").read_text(encoding="utf-8"))
    left = ("final_open_orders", "unpaid_receivables", "pending_entitlements")  # 5.6.14
    assert [written[name] for name in left] == [[], [], []]
    for shown in (str(flat), str(project), project.name, str(Path.home())):
        assert shown not in text


@pytest.mark.parametrize(
    ("kind", "terms", "ex", "held"),
    [("capital_reduction", {"cash_per_share": 500.0}, 10, 100),
     ("split", {}, 10, 100),
     ("capital_reduction", {"cash_per_share": 500.0}, 8, 0),  # the buy fills at its open
     ("capital_reduction", {"cash_per_share": 500.0}, 16, 0)],  # after the run's end
)  # fmt: skip
def test_a_share_event_still_waiting_for_its_terms_is_listed(
    project: Path, tmp_path: Path, kind: str, terms: dict[str, float], ex: int, held: int
) -> None:
    """#919 Decisions, 38: 100 shares at 1,000 of the one name, bought at the open of
    2019-01-08. An event taking effect on the 10th whose terms the run never sees is one row,
    with the shares held as its session started; nothing is in the other two money lists. One
    taking effect before the shares were held, or after the run, is no row."""
    root = waiting(tmp_path / "waiting", kind, dt.date(2019, 1, ex), **terms,
                   ratio_new_per_old=2.0 if kind == "split" else 0.5,
                   price_factor=0.5 if kind == "split" else 1.0)  # fmt: skip
    written = at_the_end(root)
    row = {"instrument_id": "KR:T00001", "kind": kind, "qty": held, "amount_minor": None}
    assert written["pending_entitlements"] == ([row] if held else [])
    assert written["unpaid_receivables"] == []


def at_the_end(root: Path) -> Any:
    """`metrics.json` of a run from 2019-01-07 to 2019-01-15 that puts 100,000 on the one
    name: 100 shares from the open of the 8th."""
    one = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                      rebalance=nx.daily(), portfolio=nx.top(1))  # fmt: skip
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        got = nx.backtest(one, snapshot=str(root), start="2019-01-07",
                          end="2019-01-15", capital=100_000)  # fmt: skip
    assert got.path is not None
    return json.loads((got.path / "metrics.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("known", "held"), [((1, 2), 200), ((1, 10), 100), ((1, 11), 100)])
def test_a_waiting_row_holds_what_the_account_held_as_its_session_started(
    project: Path, tmp_path: Path, known: tuple[int, int], held: int
) -> None:
    """#919 Decisions, 41: a 2-for-1 split effective on the 9th, then a capital reduction on
    the 10th waiting for its terms. With the split's ratio public beforehand the account
    holds 200 as the 10th starts; public at that start or later, the 100 it still held, and
    the listing does not convert them again."""
    when = dt.datetime(2019, *known, tzinfo=dt.UTC)
    split = action("W1", "split", dt.date(2019, 1, 9), when,
                   ratio_new_per_old=2.0, ratio_num=2, ratio_den=1, price_factor=0.5)  # fmt: skip
    root = waiting(tmp_path / "waiting", "capital_reduction", dt.date(2019, 1, 10), split,
                   cash_per_share=500.0, ratio_new_per_old=0.5, price_factor=1.0)  # fmt: skip
    (row,) = at_the_end(root)["pending_entitlements"]
    assert (row["kind"], row["qty"]) == ("capital_reduction", held)


def test_a_path_in_the_packages_own_words_is_masked(
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """A calendar's `source` is the producer's own description (TDS 5.4)."""
    shutil.copytree(flat, other := tmp_path / "other")
    data = json.loads((other / "tds.json").read_text(encoding="utf-8"))
    for f in next(d["files"] for d in data["datasets"] if d["name"] == "calendar_sessions"):
        table = pq.read_table(part := other / f["path"])
        at = table.schema.get_field_index("source")
        said = pa.array(["built from /home/someone/cal.csv"] * table.num_rows,
                        table.schema.field(at).type)  # fmt: skip
        pq.write_table(table.set_column(at, "source", said), part)
        f.update(bytes=part.stat().st_size)
    (other / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(other)
    got = run(other)
    assert got.manifest["markets"]["KR"]["calendar_sources"] == ["<local path>"]
    assert "someone" not in (got.path / "manifest.json").read_text(encoding="utf-8")


def test_the_blocks_of_the_packages_words_keep_what_is_no_path() -> None:
    kept = {"profiles": {"tds:minimal-daily@1.0": {"declared": True}}, "rows": [3, None]}
    assert masked_text(kept) == kept
    assert masked_text({"fallbacks": [{"dataset": "~/bars"}]}) == {
        "fallbacks": [{"dataset": "<local path>"}]}  # fmt: skip
    assert masked_text({"profiles": {"/mnt/p": 1}}) == {"profiles": "<local path>"}


def test_both_files_say_the_user_functions_were_not_probed(flat: Path, project: Path) -> None:
    """#919 Decisions, 34, from a run."""
    got = run(flat, signal=last_close)
    written = json.loads((got.path / "metrics.json").read_text(encoding="utf-8"))
    said = written["provenance"]["assumptions"]
    assert said == got.manifest["assumptions"]
    assert sum("were not probed for look-ahead" in line for line in said) == 1
    assert got.manifest["checks"]["truncation_probe"] == {
        "run": False, "user_functions": 1, "waits_for": "T6.9"}  # fmt: skip


def test_the_assumptions_hold_the_runs_markets_fallbacks_alone(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#919 Decisions, 19: another market's fallback is not a line of this run."""

    def with_fallbacks(*given: Any) -> Any:
        got = prepare(*given)
        profiles, capabilities, _ = got.snapshot._decided
        taken = [FallbackRecord("F-15", "market_rules", "US", 1),
                 FallbackRecord("F-16", "bars_1d", "KR", 1)]  # fmt: skip
        got.snapshot._decided = (profiles, capabilities, taken)
        return got

    monkeypatch.setattr("nexusbt.api._run.prepare", with_fallbacks)
    said = " ".join(run(flat).manifest["assumptions"])
    assert "fallback F-16" in said
    assert "F-15" not in said


def test_a_refused_run_is_not_recorded_and_a_failed_one_not_sealed(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(NotImplementedError, match="less than one minor unit"):
        run(flat, capital=0.4)
    assert not (project / "runs").exists()

    def broken(*_: Any) -> Any:
        raise RuntimeError("the loop broke")

    monkeypatch.setattr("nexusbt.api._run.simulate", broken)
    with pytest.raises(RuntimeError, match="the loop broke"):
        run(flat)
    assert sealed(project) == []


def edited(flat: Path, at: Path, dividends: list[dict[str, Any]], params: Any = None) -> Path:
    """A copy of `flat` whose `corporate_actions` hold `dividends` (rows of `action`), and whose
    declaration `params` of that dataset are `params`."""
    root = shutil.copytree(flat, at)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    entry = next(d for d in data["datasets"] if d["name"] == "corporate_actions")
    for k, f in enumerate(entry["files"]):
        table = pq.read_table(part := root / f["path"])
        rows = list(dividends) if k == 0 else []
        table = pa.Table.from_pylist(rows, schema=table.schema)
        pq.write_table(table, part)
        f.update(bytes=part.stat().st_size, rows=table.num_rows)
    entry["params"] = params
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def test_minimal_daily_package_E18_before_any_fill(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """4.3: a package whose prices are not raw is E18 through the real input path."""
    root = shutil.copytree(flat, tmp_path / "mini")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    data["profiles"] = ["tds:minimal-daily@1.0"]
    bars = next(d for d in data["datasets"] if d["kind"] == "bars")
    bars["params"]["price_basis"] = "split_adjusted"
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    with pytest.raises(c.CapabilityError, match=r"backtest needs raw bars \(price_basis = raw\)"):
        run(root)
    assert not (project / "runs").exists()  # before any fill, and before the run: no row


@pytest.mark.parametrize(
    ("kind", "rule", "dates", "error", "said"),
    [("cash_dividend", None, [None], c.CapabilityError,
      "each cash distribution: 1 of KR's have none, and the package declares no"
      " pay_date_when_missing"),
     ("cash_dividend", None, [dt.date(2015, 6, 5), None], c.CapabilityError, "1 of KR's"),
     ("special_dividend", None, [None], c.CapabilityError, "1 of KR's have none"),
     ("return_of_capital", None, [None], c.CapabilityError, "1 of KR's have none"),
     ("cash_dividend", {"rule": "pay_date"}, [None], c.SnapshotError,
      r'pay_date_when_missing \{"rule": "pay_date"\} is not a declaration the engine reads')],
)  # fmt: skip
def test_missing_pay_date_declaration_E18_at_start(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path, kind: str, rule: Any, dates: list[Any],
    error: Any, said: str,
) -> None:  # fmt: skip
    """5.6.11, #919 Decision 48: a cash distribution row of the market with no `pay_date`,
    wherever it is (2015, before a run over 2019), of any of the three kinds (#1083 Decision
    5), and no declaration is E18 before the run; a declaration of neither form TDS 5.11
    gives is E14 there (Decision 4). The controls run: the row with its date, and the row
    without it under `{"rule": "ex_date"}`."""
    known = dt.datetime(2015, 5, 1, tzinfo=dt.UTC)
    rows = [action(f"D{k}", kind, dt.date(2015, 6, 1 + k), known, cash_per_share=1.0,
                   pay_date=d) for k, d in enumerate(dates)]  # fmt: skip
    root = edited(
        flat, tmp_path / "pay", rows, None if rule is None else {"pay_date_when_missing": rule}
    )
    with pytest.raises(error, match=said) as raised:
        run(root)
    assert not (project / "runs").exists()
    if error is c.SnapshotError:
        assert raised.value.parts["where"] == "params of dataset corporate_actions"
    paid = edited(
        flat, tmp_path / "paid", rows[:1] and [{**rows[0], "pay_date": dt.date(2015, 6, 5)}]
    )
    declared = edited(flat, tmp_path / "declared", [{**rows[0], "pay_date": None}],
                      {"pay_date_when_missing": {"rule": "ex_date"}})  # fmt: skip
    with warnings.catch_warnings():  # the controls run
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        run(paid)
        run(declared)
    assert len(sealed(project)) == 2


def test_G132_unreadable_data_aborts_unsealed(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G-132: a `bars` file removed after the run opened, and its read fails: E14 naming the
    dataset and the file, the index row `aborted`, nothing sealed."""
    root = shutil.copytree(flat, tmp_path / "gone")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    bars = next(d for d in data["datasets"] if d["kind"] == "bars")
    first = bars["files"][0]["path"]
    original = _inputs.targets

    def removing(*a: Any, **k: Any) -> Any:
        (root / first).unlink()
        return original(*a, **k)

    monkeypatch.setattr("nexusbt.api._run._inputs.targets", removing)
    with pytest.raises(c.SnapshotError) as stopped:
        run(root)
    text = str(stopped.value)
    assert f"dataset {bars['name']}, file {first}" in text
    assert "TDS-M004 listed file is missing" in text
    with closing(sqlite3.connect(project / "runs" / "index.sqlite")) as db:
        assert db.execute("SELECT status FROM runs").fetchall() == [("aborted",)]
    assert sealed(project) == []


def test_a_ruined_run_warns_and_says_so(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
    recwarn: pytest.WarningsRecorder,
) -> None:  # fmt: skip
    """E38 (6.6) and 5.7's "n/a (ruin)". The loop's own ruin is `test_ruin.py`'s; here its
    state is set, to see what the run does with it."""

    def ruined(*given: Any) -> SimResult:
        done = simulate(*given)
        state = dataclasses.replace(done.state, ruined=True, ruined_session=done.sessions[-1])
        return dataclasses.replace(done, state=state)

    monkeypatch.setattr("nexusbt.api._run.simulate", ruined)
    with pytest.warns(UserWarning, match="sleeve KR ruined on 2019-01-11"):
        got = run(flat)
    statuses = dict(zip(got.metrics["metric"].to_pylist(), got.metrics["status"].to_pylist(),
                        strict=True))  # fmt: skip
    assert statuses["cagr"] == "ruin"

    # a run that is not saved warns of no ruin (the note from #1002, (c))
    def unwritable(*_: Any) -> Any:
        raise OSError("no room")

    monkeypatch.setattr("nexusbt.artifacts._runstore.RunTxn.write_json", unwritable)
    recwarn.clear()
    with pytest.raises(OSError, match="no room"):
        run(flat)
    assert not [w for w in recwarn.list if "ruined" in str(w.message)]


def test_a_run_that_fails_after_its_start_releases_its_pins(
    flat: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note from #1002, (b): the index keeps the row as aborted and releases its pin.
    The root pin stays: another `runs/` folder's run of the same id may share its name."""
    shutil.copytree(flat, tmp_path / "root" / "synth-0001")
    (tmp_path / "root" / "LATEST").write_text("synth-0001", encoding="utf-8")
    root_pins: list[list[str]] = []

    def broken(*_: Any) -> Any:
        root_pins.append([p.name for p in (tmp_path / "root" / "PINS").glob("*/*")])
        raise RuntimeError("the loop broke")

    monkeypatch.setattr("nexusbt.api._run.simulate", broken)
    with pytest.raises(RuntimeError, match="the loop broke"):
        run(tmp_path / "root")
    assert len(root_pins[0]) == 1  # written as the run started
    assert [p.name for p in (tmp_path / "root" / "PINS").glob("*/*")] == root_pins[0]

    # and a start that fails, here its E30 raised as an error, releases too
    def strictly() -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            nx.backtest(strategy(), snapshot=str(flat), start="2019-01-07", end="2019-01-11")

    monkeypatch.undo()  # the loop is whole again, and the folder the test's still
    monkeypatch.chdir(project)
    with pytest.raises(UserWarning, match="root pin not written"):
        strictly()
    with closing(sqlite3.connect(project / "runs" / "index.sqlite")) as db:
        assert db.execute("SELECT status FROM runs").fetchall() == [("aborted",)] * 2
        released = db.execute("SELECT ts_released FROM pins").fetchall()
    assert [when is not None for (when,) in released] == [True, True]


def test_the_hash_and_source_params_read_the_values_as_given(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note from #1002, (a): two paths the manifest masks alike are two runs. No
    parameter of a strategy takes a path today; here the prepared values are set."""
    ids = []
    for path in ("/somewhere/one", "/somewhere/two"):

        def with_path(*given: Any, held: str = path) -> Any:
            return dataclasses.replace(prepare(*given), params={"table": held})

        monkeypatch.setattr("nexusbt.api._run.prepare", with_path)
        got = run(flat)
        kept = json.loads((got.path / "source" / "params.json").read_text(encoding="utf-8"))
        assert kept["params"] == {"table": path}
        assert path not in (got.path / "manifest.json").read_text(encoding="utf-8")
        ids.append(got.run_id.split("-")[-1])
    assert ids[0] != ids[1]


STRATEGY = (
    "nx.Strategy(universe=nx.universe('KR'), signal=nx.Price.close.latest,\n"
    "            rebalance=nx.daily(), portfolio=nx.top(2))"
)


def strategy() -> nx.Strategy:
    return nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(2),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("given", "error", "said"),
    [({"capital": -1}, c.ConfigError, "config — argument capital=-1\n"),
     ({"segment": "no"}, c.ConfigError, "config — argument segment='no'\n"),
     ({"scenarios": ["cost2x"]}, NotImplementedError, r"not take \['scenarios'\]"),
     ({"method": "cpcv", "save": False}, NotImplementedError, r"\['method', 'save'\]"),
     ({"stat": 1}, TypeError, "unexpected keyword argument 'stat'"),
     # what would be dropped or read as another thing in silence
     ({"snapshot": ""}, TypeError, "snapshot is the path of a package or a data root, not ''"),
     ({"snapshot": 123}, TypeError, "not 123"),
     ({"params": 0}, TypeError, "params is a mapping of names to values, not 0"),
     ({"sleeves": [("KR", 1.0)]}, TypeError, "sleeves is a mapping")],
)  # fmt: skip
def test_what_the_public_arguments_refuse(
    flat: Path, project: Path, given: dict[str, Any], error: type[Exception], said: str
) -> None:
    week: dict[str, Any] = {
        "snapshot": str(flat), "start": dt.date(2019, 1, 7), "end": "2019-01-11"}  # fmt: skip
    with pytest.raises(error, match=said):
        nx.backtest(strategy(), **week | given)
    assert not (project / "runs").exists()


@nx.factor(window=6, inputs=[nx.Price.close])
def sixth_close(close: Any) -> Any:
    return close[-1]


def decisions(got: Any) -> pa.Table:
    return pq.read_table(got.path / "decisions.parquet")


def test_every_decision_of_the_schedule_has_a_row(flat: Path, project: Path) -> None:
    """5.1.3, #1036 Decisions 1, 2, 4 and 6: a daily week is five decisions. A factor of six
    sessions has no score on the first two, which select nothing and have a row all the same."""
    got = run(flat, signal=sixth_close)
    table = decisions(got)
    assert table.column_names == [f.name for f in dataclasses.fields(nx.DecisionContext)]
    ids = [f"KR:201901{day:02d}:KR_close" for day in (7, 8, 9, 10, 11)]
    assert table["decision_id"].to_pylist() == ids
    named = set(pq.read_table(got.path / "targets.parquet")["decision_id"].to_pylist())
    assert named == set(ids[2:])  # every id of the targets is here, not the reverse
    assert table.to_pylist()[0] == {
        "decision_id": ids[0], "snapshot_id": got.manifest["snapshot_id"],
        "snapshot_semantic_hash": got.manifest["snapshot_semantic_hash"], "sleeve_id": "KR",
        "calendar_id": "XKRX", "session_date": dt.date(2019, 1, 7),
        "decision_ts": dt.datetime(2019, 1, 7, 6, 30, tzinfo=dt.UTC), "clock": "KR_close",
        "availability_policy": None, "scheduled": True, "anchor_decision_id": None,
    }  # fmt: skip
    assert table["availability_policy"].null_count == table["anchor_decision_id"].null_count == 5
    # 3.9 (#1058): the first screen counts these rows, not the decisions `targets.parquet` names
    assert f"(0.0 y, {table.num_rows} decisions)" in str(got).splitlines()[0]


@pytest.mark.parametrize(("declared", "written"), [
    ("next_session_open", "next_session_open"),
    ("/srv/rules/late.csv", "<local path>"),  # a shareable file holds no path (5.9.3)
    (["a", "b"], '["a", "b"]'),  # not a name: as tds.json writes it
])  # fmt: skip
def test_the_availability_policy_is_the_one_the_package_declares(
    flat: Path, project: Path, declared: object, written: str
) -> None:
    root = shutil.copytree(flat, project / "declared")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    data["policies"] = {"availability_default": declared}
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    assert decisions(run(root))["availability_policy"].to_pylist() == [written] * 5


def test_the_calendar_id_is_masked_as_the_manifests_is() -> None:
    """5.9.3: `decisions.parquet` is a shareable file. No run reaches this yet, a calendar no
    rules pack names being refused before it."""
    day, at = dt.date(2019, 1, 7), dt.datetime(2019, 1, 7, 6, 30, tzinfo=dt.UTC)
    grid = c.DecisionGrid("KR", "me/XKRX", "KR_close", day, day, (day,), (at,))
    table = decisions_table(grid, "synth-0001", "0" * 64, None)
    assert table["calendar_id"].to_pylist() == ["<local path>"]


def test_the_decisions_hash_is_the_value_hash_of_the_table(flat: Path, project: Path) -> None:
    """5.9.2, #1036 Decision 3: the same run gives the same hash; another period or another
    clock gives another."""

    def hashed(**given: Any) -> str:
        got = run(flat, **given)
        found = str(got.manifest["decision_contexts_hash"])
        assert found == got.manifest["outputs"]["decisions.parquet"]["value_sha256"]
        assert found == table_value_hash(decisions(got), ("decision_id",))
        return found

    first = hashed()
    assert hashed() == first
    assert hashed(end="2019-01-10") != first

    two = make_snapshot(
        project / "two", preset="small", markets=("KR", "US"), n_kr=4, n_us=3,
        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29),
    )  # fmt: skip
    manifests = [run(two).manifest, run(two, clock="US_close").manifest]
    assert [m["clock"] for m in manifests] == ["KR_close", "US_close"]
    assert manifests[0]["decision_contexts_hash"] != manifests[1]["decision_contexts_hash"]


def test_nx_backtest_reruns_to_the_same_outputs(flat: Path, project: Path) -> None:
    (project / "mine.py").write_text(
        f"import nexusbt as nx\nnx.backtest({STRATEGY}, snapshot={str(flat)!r},\n"
        "            start='2019-01-07', end='2019-01-11', scenarios=False)\n",
        encoding="utf-8",
    )
    subprocess.run([sys.executable, "mine.py"], cwd=project, check=True, capture_output=True)
    (first,) = sealed(project)
    again = nx.rerun(first.name)
    assert again.comparison == "outputs identical (value, physical)"
    assert again.manifest is not None
    before = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    levels = (before["data"]["check_level"], again.manifest["data"]["check_level"])
    assert levels == ("manifest", "schema")  # a rerun reads higher, and says so
    table = before["outputs"]["decisions.parquet"]  # the line is about this table too
    assert set(table) == {"value_sha256", "physical_sha256"}
    assert again.manifest["outputs"]["decisions.parquet"] == table
    assert again.manifest["decision_contexts_hash"] == before["decision_contexts_hash"]


def called(root: Path, **given: Any) -> Any:
    """`nx.backtest` of `strategy()` over a week, as a person calls it."""
    week: dict[str, Any] = {"snapshot": str(root), "start": "2019-01-07", "end": "2019-01-11"}
    with warnings.catch_warnings():  # the package has no data root: E30, `retention`
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        return nx.backtest(strategy(), **week | given)


def test_what_backtest_does_not_take_yet(flat: Path, project: Path) -> None:
    anything: Any = "momentum"
    with pytest.raises(NotImplementedError) as other:
        nx.backtest(anything, snapshot=str(flat))
    assert str(other.value) == "backtest of a str"
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        opened = nx.open(str(flat))
    with pytest.raises(NotImplementedError) as held:
        called(flat, snapshot=opened)
    assert str(held.value) == "backtest does not take an opened Snapshot yet: give its path"
    assert not (project / "runs").exists()


def test_realistic_with_unverified_tables_is_E23(  # noqa: N802 - the error's number
    flat: Path, project: Path
) -> None:
    """#1085's criterion and Decisions 12 and 14: `realistic` with the shipped table, whose
    rows are not verified (0 of 48), stops before the run with E23 naming each empty (country,
    year, side, component); with a gap filled it would still be E18, as `realistic` is not
    built (T4.5)."""
    kr = {"defaults": {"start": "2019-01-07", "end": "2019-01-11"}, "data": {"path": str(flat)}}
    with pytest.raises(c.CostTableError) as stopped:
        run_backtest(strategy(), kr | {"costs": {"profile": "realistic"}}, {})
    assert stopped.value.code == "E23"
    assert stopped.value.parts["what"] == (
        "the cost table has no verified rows for (KR, 2019, buy, commission),"
        " (KR, 2019, sell, commission), (KR, 2019, sell, tax)")  # fmt: skip

    def verified(name: str) -> list[dict[str, str]]:
        rows = _resource(name)
        return [r | {"verified": "true"} for r in rows] if name == TABLE else rows

    # every row verified leaves the commission and KONEX's sale tax (no KONEX row ships, and
    # KONEX is a price group of KR); with those added, the run reaches E18
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("nexusbt.api._prepare._resource", verified)
        with pytest.raises(c.CostTableError) as still:
            run_backtest(strategy(), kr | {"costs": {"profile": "realistic"}}, {})
        assert "(KR, 2019, sell, tax)" in still.value.parts["what"]
        every = [{"country": "KR", "market": "*", "side": s, "component": k, "bps": "1",
                  "min_amount": "0", "valid_from": "2000-01-01", "valid_to": "", "source": "-",
                  "verified": "true"}
                 for s, k in (("buy", "commission"), ("sell", "commission"),
                              ("sell", "tax"))]  # fmt: skip
        patch.setattr("nexusbt.api._prepare._resource",
                      lambda n: verified(n) + every * (n == TABLE))  # fmt: skip
        with pytest.raises(c.CapabilityError, match=re.escape("cost_profile='realistic'")):
            run_backtest(strategy(), kr | {"costs": {"profile": "realistic"}}, {})
    assert not (project / "runs").exists()


def test_outside_thin_backtest_E18(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """#919 Decision 46: a second market, a limit order and a cost setting (and a strategy's
    `costs=`) are one E18 before the run, each named; the boundary is `none` and the default."""
    two = make_snapshot(tmp_path / "two", preset="small", markets=("KR", "US"), n_kr=2, n_us=2,
                        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29))  # fmt: skip
    both = nx.Strategy(universe=nx.universe("KR+US"), signal=nx.Price.close.latest,
                       rebalance=nx.daily(), portfolio=nx.top(2), costs="mine")  # fmt: skip
    days = {"start": "2019-01-07", "end": "2019-01-11"}
    given = {"defaults": days, "data": {"path": str(two)}, "execution": {"order": "limit"},
             "costs": {"profile": "realistic"}}  # fmt: skip
    with pytest.raises(c.CapabilityError) as stopped:
        run_backtest(both, given, {})
    text = str(stopped.value)
    for named in (
        "a second market is asked for (US)",
        "Strategy(costs=) is set",
        "order_type='limit'",
    ):
        assert named in text
    assert "realistic" not in text  # #1085 Decision 14: its E23 comes once these are fixed
    assert not (project / "runs").exists()  # a refusal records nothing: no row, no pin
    kr: dict[str, Any] = {"defaults": days, "data": {"path": str(flat)}}
    with pytest.raises(c.CapabilityError, match=re.escape("cost_sensitivity=(0, 1)")):
        run_backtest(strategy(), kr | {"costs": {"sensitivity": [0, 1]}}, {})
    assert not (project / "runs").exists()
    with warnings.catch_warnings():  # the package has no data root: E30, `retention`
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        for costs in ({}, {"profile": "none"}):  # no cost is what the thin backtest runs
            run_backtest(strategy(), kr | {"costs": costs}, {})
    assert len(sealed(project)) == 2


def test_no_cash_interest_is_booked_whatever_the_rate(
    flat: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G-119 (c) and the issue's case 2: flat prices at 365 bp. The NAV stays the capital;
    the rate is the Sharpe's `rf_t` alone."""
    toml = project / "nexusbt.toml"
    toml.write_text(toml.read_text() + "[account]\ncash_rate_bps = 365\n", encoding="utf-8")
    navs: set[int] = set()
    rates: list[list[float]] = []

    def looped(*asked: Any) -> SimResult:
        done = simulate(*asked)
        navs.update(s.value_minor for s in done.steps)
        return done

    def charged(*asked: Any) -> list[float]:
        rates.append(excess_rate(*asked))
        return rates[-1]

    monkeypatch.setattr("nexusbt.api._run.simulate", looped)
    monkeypatch.setattr("nexusbt.api._run.excess_rate", charged)

    def figures(start: str, end: str) -> dict[str, tuple[float | None, str | None]]:
        got = called(flat, capital=1_000_000, start=start, end=end)
        return {r["metric"]: (r["value"], r["status"]) for r in got.metrics.to_pylist()}

    # 6 valuation dates, 5 returns, 11 to 14 January a weekend between them
    weekend = figures("2019-01-09", "2019-01-16")
    assert weekend["period_return"] == weekend["volatility"] == (0.0, None)
    # 365 bp over 365 days is 0.0001 a calendar day: each return's, by the days it spans
    assert rates[-1] == pytest.approx([0.0001, 0.0001, 0.0003, 0.0001, 0.0001])
    # r - rf is 0 less those: in units of 0.0001, mean -1.4 and sample variance 0.8
    assert weekend["sharpe"][0] == pytest.approx(-1.4 / 0.8**0.5 * 252**0.5)
    # no weekend inside: the excess is one number each day
    assert figures("2019-01-07", "2019-01-11")["sharpe"] == (None, "zero variance")
    assert navs == {1_000_000}  # every session of both runs: no interest is booked


def test_manifest_records_immediate_settlement(flat: Path, project: Path) -> None:
    manifest = called(flat).manifest
    assert manifest["policies"]["settlement"] == "immediate"
    assert manifest["sim_config"]["settlement"] == "immediate"
    assert "immediate settlement research model" in manifest["assumptions"]


def test_manifest_lists_rows_not_checked_at_the_default_level(flat: Path, project: Path) -> None:
    """4.4: at the default `[data] verify = "manifest"` no row is checked, and the manifest
    names what was not."""
    data = called(flat).manifest["data"]
    assert (data["check_level"], data["verified_stamp"]) == ("manifest", None)
    left = nexusbt_tds.check(flat, level="manifest").unchecked
    assert {"TDS-S001", "TDS-D001", "TDS-V001"} <= set(left)
    assert sorted(data["unchecked"]) == sorted(left)  # all of them, not a few
    assert {p["result"] for p in data["profiles"].values()} == {"not_checked"}


def retyped(flat: Path, at: Path, change: Any) -> Path:
    """A copy of `flat` whose `bars` files are `change` of each table."""
    root = shutil.copytree(flat, at)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for f in next(d for d in data["datasets"] if d["kind"] == "bars")["files"]:
        table = change(pq.read_table(part := root / f["path"]))
        pq.write_table(table, part)
        f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def refused_at_the_open(root: Path, project: Path, said: str) -> None:
    """E14 at the open, at the default level, for a backtest, a pipeline and `screen`, and
    nothing is recorded (#919 Decision 47)."""
    pipe = nx.Pipeline({"c": nx.Price.close.latest})
    where = str(root)
    calls: list[Callable[[], Any]] = [
        lambda: run(root),
        lambda: nx.run_pipeline(pipe, start="2019-01-07", end="2019-01-11", snapshot=where),
        lambda: nx.screen(nx.Price.close.latest, snapshot=str(root)),
    ]
    for call in calls:
        with pytest.raises(c.SnapshotError) as stopped:
            call()
        assert said in str(stopped.value)
    assert not (project / "runs").exists()


def test_close_column_float32_refused_E14(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """1000.1 stored as float32 reads as 1000.0999755859375: refused when the package is
    opened, not widened and used."""
    root = retyped(flat, tmp_path / "f32", lambda t: t.set_column(
        t.schema.get_field_index("close"), "close", t["close"].cast(pa.float32())))  # fmt: skip
    refused_at_the_open(root, project, "close is float, TDS type f64 (TDS-S002)")


def test_tzless_time_column_refused_E14(  # noqa: N802 - plan T3.13c's name
    flat: Path, project: Path, tmp_path: Path
) -> None:
    def naive(table: pa.Table) -> pa.Table:
        at = table.schema.get_field_index("ts_start")
        return table.set_column(at, "ts_start", table["ts_start"].cast(pa.timestamp("us")))

    refused_at_the_open(retyped(flat, tmp_path / "naive", naive), project,
                        "ts_start is timestamp[us], wants UTC us (TDS-S004)")  # fmt: skip


# The headline of the first screen (3.9; T3.13d, #920), the first piece of it.


def screen(root: Path, market: str = "KR", **days: str) -> str:
    """`str(run)` of a daily top-2 backtest of `market` over `days` (a week by default)."""
    strategy = nx.Strategy(
        universe=nx.universe(market), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    window = days or {"start": "2019-01-07", "end": "2019-01-11"}
    given = {"defaults": window, "data": {"path": str(root)}}
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        return str(run_backtest(strategy, given, {"n": 3}))


def places(text: str) -> dict[str, str]:
    """The headline's lines by their first word; an indented line continues the one above."""
    found: dict[str, str] = {}
    last = ""
    for line in text.splitlines()[3:]:
        if line.startswith(" "):
            found[last] += "\n" + line
        else:
            last = line.split()[0]
            found[last] = line
    return found


def test_headline_opens_the_first_screen_in_its_order(week: tuple[str, str]) -> None:
    text = week[0]
    first, simulated, blank, *_ = text.splitlines()
    assert re.fullmatch(
        r"\w+ · 2019-01-07 → 2019-01-11 \(0\.0 y, 5 decisions\) · capital .*", first
    )  # the name is the entry file's: pytest's, here
    assert simulated.startswith("simulated from past data")
    assert blank == ""
    assert list(places(text)) == ["return", "trust", "costs", "assumed", "data", "details"]
    assert places(text)["details"] == "details   run.details() · nexusbt backtest … --full"


def test_costs_place_of_a_run_with_no_costs_of_its_own(week: tuple[str, str]) -> None:
    """3.9 rule 3, #1085 Decisions 2 and 9: the profile `none` with the shipped table, which
    has no verified row; the details say it too, and why the cost lines are not shown."""
    said = "own costs not set · statutory charges not booked (no verified row)"
    assert places(week[0])["costs"].startswith(f"costs     {said} · turnover ")
    assert f"· costs {said} · markets " in week[1]
    why = "not shown: no costs of your own were set (no costs booked)"
    assert f"{'cost drag / year':<22}{why}" in week[1].splitlines()
    assert f"{'cost sensitivity':<22}{why}" in week[1].splitlines()


def test_headline_places_not_built_take_the_not_built_form(week: tuple[str, str]) -> None:
    got = places(week[0])
    soon = "n/a (not built yet; available after ticket {})"
    assert f"PSR(0) {soon.format('T3.13a')}" in got["trust"]
    assert f"candidates in the family: {soon.format('#860')}" in got["trust"]
    assert f"luck: {soon.format('#860')}" in got["trust"]
    assert f"break-even: {soon.format('#841')}" in got["costs"]


def test_headline_benchmark_and_excess_not_built(week: tuple[str, str]) -> None:
    under = places(week[0])["return"]
    assert "benchmark n/a (not built yet; available after ticket T4.6)" in under
    assert "excess n/a (not built yet; available after ticket T4.12)" in under
    assert "over the period" not in under  # a unit belongs to a number, not to an n/a


def test_headline_assumed_names_the_order_settlement_and_dividends(
    week: tuple[str, str],
) -> None:
    assert places(week[0])["assumed"] == (
        "assumed   market at next open · immediate settlement · dividends pre-withholding"
        " · fill qty capped by realized session volume (ex-post)"
    )


def test_fill_cap_place_reads_the_assumption_sentence(week: tuple[str, str]) -> None:
    """3.9 rule 5 and 5.6.6 (#1087 Decisions, 2): under the default cap, the headline's
    `assumed` and the details' `assumptions` print the session form of 3.9's templates, the
    details' once, in the fill cap's place, after the settlement and before what the data
    added; 5.6.6's whole sentence is the manifest's, and `no fill cap` is gone from both."""
    head, details = week
    said = "fill qty capped by realized session volume (ex-post)"
    assert places(head)["assumed"].endswith(f"· {said}")
    (line,) = lined(details, "assumptions")
    assert f" · immediate settlement · {said} · gross " in line
    assert line.count("capped by") == 1
    assert "no fill cap" not in head + details


def test_evaluation_label_is_research_data(week: tuple[str, str]) -> None:
    assert "evaluation research data" in places(week[0])["trust"]


def test_headline_trust_prints_the_sharpe_with_its_standard_error(
    week: tuple[str, str], project: Path, moving: Path
) -> None:
    """Over 50 sessions of moving prices: `Sharpe {s} ± {se} (IID-based)`, and under one year it
    says so. (The `flat` package's prices do not move: its Sharpe has no variance.)"""
    text = screen(moving, start="2019-01-07", end="2019-03-28")
    trust = places(text)["trust"].splitlines()[0]
    assert re.match(
        r"trust {5}Sharpe \S*\d+\.\d\d ± \d+\.\d\d \(IID-based\) · "
        r"under one year: \d+ sessions · PSR\(0\)", trust)  # fmt: skip
    assert "Sharpe n/a (zero variance) ± n/a (T < 30)" in places(week[0])["trust"]
    short = screen(moving, start="2019-01-07", end="2019-01-11")  # 4 returns: fewer than 30
    assert "± n/a (T < 30) (IID-based)" in places(short)["trust"]


def test_first_screen_prints_the_capital_and_marks_a_default(
    flat: Path, week: tuple[str, str], project: Path, tmp_path: Path
) -> None:
    """#920 Decision 1 and its place (2026-12-02): the end of the first line, in the currency's
    form, marked `(default)` only where nobody chose it."""
    first = week[0].splitlines()[0]
    assert first.endswith(" · capital 1,000,000,000 KRW (default)")
    chosen = run(flat, capital=50_000_000)
    assert str(chosen).splitlines()[0].endswith(" · capital 50,000,000 KRW")
    us = make_snapshot(tmp_path / "us", preset="small", markets=("US",), n_us=4,
                       start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29))  # fmt: skip
    got = screen(us, "US").splitlines()[0]
    assert got.endswith(" · capital 1,000,000.00 USD (default)")  # USD has two decimals


def test_a_run_under_one_year_prints_the_period_return_not_a_cagr(
    flat: Path, project: Path, long: Path
) -> None:
    """3.9 rule 8: no annualised figure anywhere on the screen; the form switches where the
    metrics' own CAGR status does, one year of calendar days."""
    under = screen(flat, start="2019-01-07", end="2019-03-28")
    assert "not annualised" in under
    assert not re.search(r"CAGR|/yr", under)
    assert re.search(r"turnover \d+\.\dx over the period", under)
    assert "geom" not in under
    over = screen(long, start="2018-01-08", end="2019-03-28")
    assert re.search(r"return {4}CAGR \S*\d+\.\d%", over)
    assert "excess n/a (not built yet; available after ticket T4.12))" in over
    assert "geom" not in over  # `/yr geom` follows a number, as in `4.1%/yr geom`
    assert "not annualised" not in over
    assert re.search(r"turnover \d+\.\dx/yr", over)


def test_a_run_of_one_valuation_date_prints_no_figure_per_year(flat: Path, project: Path) -> None:
    """3.9 rule 8, #920 Cases to cover 1: a day is under a year, so its turnover is of the
    period on the headline and in the details, and no `/yr` is on either screen; a run of a
    few days says the same."""
    for window in (("2019-01-09", "2019-01-09"), ("2019-01-07", "2019-01-11")):
        done = backtested(flat, "KR", None, start=window[0], end=window[1])
        assert re.search(r"turnover \d+\.\dx over the period", str(done))
        (row,) = lined(done.details(), "turnover / year")
        assert re.search(r"\d+\.\dx over the period \(under one year, 5\.7\)$", row)
        assert "/yr" not in str(done)
        assert "/yr" not in done.details()


def test_a_ruined_run_under_a_year_prints_its_turnover_of_the_period() -> None:
    """3.9 rule 8: the turnover is of the period wherever the span is under a year, which the
    span says, not the CAGR's text: a ruined run's CAGR reads `n/a (ruin)`, not `under one
    year`, and its turnover is the period's sum all the same (#920 Cases to cover 1)."""
    from nexusbt.api._headline import _costs, _row, under_a_year
    from nexusbt.api._record import metric_table
    from nexusbt.research._metrics import metrics

    day = dt.date(2024, 1, 2)
    assert under_a_year((day, day))
    assert under_a_year((day, day + dt.timedelta(days=364)))
    assert not under_a_year((day, day + dt.timedelta(days=365)))
    nav = [1_000_000, 500_000, 0, 0]
    days = [day + dt.timedelta(days=i) for i in range(len(nav))]
    table = metric_table(metrics(days, nav, [0.0] * 3, [1.0, 0.5], ruined=True), len(nav))
    assert _row(table, "cagr").reason == "ruin"
    shown = _costs(_row(table, "turnover"), under_a_year((days[0], days[-1])))[0]
    assert shown.endswith("turnover 1.5x over the period")


def test_a_metric_with_no_value_prints_its_reason_never_nan_or_inf(
    flat: Path, week: tuple[str, str], project: Path
) -> None:
    """#920 Cases to cover 2 (#919 Decision 16): over a week at one price the returns are all
    0, and over one valuation date there is no return; the Sharpe, its `± se`, the CAGR and
    the volatility print the reason their metric's status gives, on the headline and in the
    details, and no `nan` or `inf` is printed."""
    head, details = week  # the held week
    one = backtested(flat, "KR", None, start="2019-01-09", end="2019-01-09")
    for shown in (head, details, str(one), one.details()):
        assert not re.search(r"\b(nan|inf)\b", shown, flags=re.IGNORECASE)
    assert "Sharpe n/a (zero variance) ± n/a (T < 30) (IID-based)" in head
    assert re.search(r"^Sharpe\s+n/a \(zero variance\)$", details, flags=re.MULTILINE)
    assert "Sharpe n/a (fewer than 2 returns) ± n/a (no return series) (IID-based)" in str(one)
    assert "CAGR n/a (one valuation date)" in str(one)
    for name in ("vol", "Sharpe"):
        assert re.search(rf"^{name}\s+n/a \(fewer than 2 returns\)$", one.details(),
                         flags=re.MULTILINE)  # fmt: skip


def test_a_small_negative_drawdown_keeps_its_sign_and_zero_has_none() -> None:
    """#920 Cases to cover 3 (3.9 "small values", with `test_G137_small_values`): a maximum
    drawdown of -0.00002 reads `0.0020%` with 3.9's minus sign in the headline, not `0.0%` or
    `-0.0%`; an exact zero reads `0.0%`."""
    from nexusbt.api._headline import _return_and_trust, _row
    from nexusbt.api._record import metric_table
    from nexusbt.api._text import MINUS, pct
    from nexusbt.research._metrics import metrics

    names = ("period_return", "cagr", "sharpe", "sharpe_se", "max_drawdown", "turnover")

    def line(nav: list[int]) -> str:
        days = [dt.date(2024, 1, d) for d in range(2, 2 + len(nav))]
        table = metric_table(metrics(days, nav, [0.0] * (len(nav) - 1), [1.0]), len(nav))
        got = {n: _row(table, n) for n in names}
        return _return_and_trust(got, (days[0], days[-1]), len(nav) - 1)[0]

    small = line([1_000_000, 999_980, 1_000_000])
    assert small.endswith(f"max drawdown {MINUS}0.0020%")
    assert "-0.0" not in small
    assert line([1_000_000, 1_000_000, 1_000_000]).endswith("max drawdown 0.0%")
    assert pct(-0.0) == "0.0%"  # the float -0.0 is an exact zero


def test_the_same_run_prints_the_same_screen(flat: Path, project: Path) -> None:
    """INV-09: `str(run)` twice is the same text, with no clock time, path or run id in it."""
    done = run(flat)
    text = str(done)
    assert text == str(done)
    for shown in (done.run_id, str(done.path), str(project), str(flat), str(Path.home())):
        assert shown not in text
    assert not re.search(r"\d\d:\d\d", text)
    assert done.details() == done.details()  # the details too (they name the run id)
    for shown in (str(done.path), str(project), str(flat), str(Path.home())):
        assert shown not in done.details()


# The details of the first screen (3.9; T3.13d, #920).


def backtested(
    root: Path, market: str = "KR", settings: dict[str, Any] | None = None, **days: str
) -> Any:
    """The Run of a daily top-2 backtest of `market` over `days` (a week by default)."""
    strategy = nx.Strategy(
        universe=nx.universe(market), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    window = days or {"start": "2019-01-07", "end": "2019-01-11"}
    given: dict[str, dict[str, Any]] = {"defaults": window, "data": {"path": str(root)},
                                        "execution": UNCAPPED}  # fmt: skip
    given |= settings or {}
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        warnings.filterwarnings("ignore", message="(?s).*is not a KR session")  # E9, a Saturday
        return run_backtest(strategy, given, {"n": 3})


def test_details_and_full_print_the_details_after_the_headline(flat: Path, project: Path) -> None:
    """`Run.details()` is the details of 3.9, in its order, the run's id on the first line;
    the headline's last line points to it. (`--full` is tested in test_backtest_command.)"""
    done = backtested(flat)
    got = done.details().splitlines()
    assert re.fullmatch(r"\w+ {3}run \S+ {3}study: n/a \(not built yet; .*", got[0])
    assert done.run_id in got[0]
    words = ("data ", "period ", "execution ", "benchmark ", "assumptions ", "overridden ",
             "turnover / year", "orders ", "family ", "warnings ")  # fmt: skip
    order = [next(i for i, line in enumerate(got) if line.startswith(w)) for w in words]
    assert order == sorted(order)
    assert str(done).endswith("details   run.details() · nexusbt backtest … --full")


def test_lines_not_built_counts_the_headline_and_the_details(week: tuple[str, str]) -> None:
    """3.9 rule 1: `lines not built` is the places printed in the not-built form in the
    headline and the details together."""
    text, details = week
    said = int(re.search(r"lines not built (\d+)$", text.splitlines()[-2]).group(1))  # type: ignore[union-attr]
    assert said == text.count("not built yet") + details.count("not built yet")
    assert said > text.count("not built yet")  # the details have places of their own


def test_not_built_line_names_its_ticket(week: tuple[str, str]) -> None:
    """3.9's "a line not built yet": `n/a (not built yet; available after ticket {ticket})`,
    the ticket or, where none is cut, the issue; none is left without one."""
    whole = week[0] + "\n" + week[1]
    forms = re.findall(r"not built yet[^)]*\)", whole)
    assert forms
    for form in forms:
        assert re.fullmatch(r"not built yet; available after ticket (T\d+\.\d+[a-z]?|#\d+)\)", form)


def test_a_headline_of_another_settlement_is_refused() -> None:
    """#1083 Decision 7: a settlement other than immediate keeps its own refusal. The thin
    backtest refuses one before the run (E18), so only a record that says it reaches here."""
    sim = {"settlement": "T+2", "at": "open", "withholding": 0.0, "capacity_basis": "lagged_adv"}
    with pytest.raises(NotImplementedError, match=r"the headline of a run with settlement$"):
        _assumed(sim, {"KR": {}})
    assert _assumed(sim | {"settlement": "immediate"}, {"KR": {}}).startswith("assumed   ")
    # The preset's same-bar cap reads 5.6.6's session form (#1171 Decisions, 1); where no cap
    # acts, `no fill cap`.
    same_bar = sim | {"settlement": "immediate", "capacity_basis": "same_bar_volume"}
    assert _assumed(same_bar, {"KR": {}}).endswith(
        " · fill qty capped by realized session volume (ex-post)")  # fmt: skip
    uncapped = same_bar | {"capacity_basis": "none"}
    assert _assumed(uncapped, {"KR": {}}).endswith(" · no fill cap")


def test_a_run_with_a_withholding_says_it(flat: Path, project: Path) -> None:
    """#1083 Decision 7: a run with a withholding other than 0 prints its first screen and its
    details, and both say the withholding it took, not "pre-withholding"."""
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    given: dict[str, dict[str, Any]] = {
        "defaults": {"start": "2019-01-07", "end": "2019-01-11"}, "data": {"path": str(flat)},
        "dividends": {"withholding": {"KR": 0.154}},
    }  # fmt: skip
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        warnings.filterwarnings("ignore", message="(?s).*is not a KR session")
        done = run_backtest(strategy, given, {"n": 3})
    assert places(str(done))["assumed"] == (
        "assumed   market at next open · immediate settlement · dividends after withholding"
        " (KR 15.4%) · fill qty capped by realized session volume (ex-post)"
    )
    line = next(x for x in done.details().splitlines() if x.startswith("assump"))
    assert "cash earns 0% · dividends after withholding (KR 15.4%) · pre-tax ·" in line
    assert "withholding" not in line.split("pre-tax")[1]  # said once, in its own place


def test_assumptions_pre_withholding_and_pre_tax(week: tuple[str, str]) -> None:
    """5.6.11 and 5.6.11a: the assumptions line says dividends are before withholding and
    before tax, and the cash item is 3.9's constant form."""
    line = next(x for x in week[1].splitlines() if x.startswith("assump"))
    assert "cash earns 0% · dividends pre-withholding · pre-tax · immediate settlement" in line


def test_cash_interest_not_built_when_a_rate_is_given(flat: Path, project: Path) -> None:
    """#901: a cash rate other than 0 books nothing yet, so the cash item says so."""
    given = {"account": {"cash_rate_bps": 365}}
    line = next(x for x in backtested(flat, settings=given).details().splitlines()
                if x.startswith("assump"))  # fmt: skip
    assert "cash n/a (not built yet; available after ticket T4.19)" in line
    assert "cash earns" not in line


def test_the_period_line_carries_the_capital_words(
    flat: Path, week: tuple[str, str], project: Path
) -> None:
    """#920 Decision 2: the details' period line says the same words as the first line."""
    period = next(x for x in week[1].splitlines() if x.startswith("period "))
    assert " · base KRW · capital 1,000,000,000 KRW (default) · clock KR_close" in period
    given = {"defaults": {"capital": 50_000_000, "start": "2019-01-07", "end": "2019-01-11"}}
    chosen = next(x for x in backtested(flat, settings=given).details().splitlines()
                  if x.startswith("period "))  # fmt: skip
    assert " · capital 50,000,000 KRW · clock" in chosen


def test_overridden_is_named_in_the_details_and_counted_in_the_headline(
    flat: Path, project: Path
) -> None:
    """3.11 and 3.9 rule 9: a value given in one place and replaced by another is named in the
    details and counted on the headline's `data` line; none, in neither."""
    toml = project / "nexusbt.toml"
    toml.write_text(toml.read_text() + "[defaults]\ncapital = 100000000\n", encoding="utf-8")
    given = {"defaults": {"capital": 300_000_000, "start": "2019-01-07", "end": "2019-01-11"}}
    done = backtested(flat, settings=given)
    named = "defaults.capital 300000000 (backtest()) over 100000000 (nexusbt.toml)"
    assert f"overridden   1: {named}" in done.details()
    assert " · overridden 1 · lines not built" in str(done)
    plain = backtested(flat)
    assert "overridden   none" in plain.details()
    assert "overridden " not in str(plain).split("data      ")[1]  # k = 0 is left out


def test_the_first_line_says_what_was_asked_where_it_differs(
    flat: Path, week: tuple[str, str], project: Path
) -> None:
    """#920 Decision 3: ` · asked from {start}`, ` · asked to {end}` or both, inside the
    parentheses, only where the request is not the period valued; a start on a Saturday is
    valued from the Monday."""
    both = backtested(flat, start="2019-01-05", end="2019-01-12")
    assert re.search(
        r"\(0\.0 y, 5 decisions · asked 2019-01-05 → 2019-01-12\) · capital", str(both)
    )
    first = str(backtested(flat, start="2019-01-05", end="2019-01-11")).splitlines()[0]
    assert "5 decisions · asked from 2019-01-05) · capital" in first
    last = str(backtested(flat, start="2019-01-07", end="2019-01-12")).splitlines()[0]
    assert "5 decisions · asked to 2019-01-12) · capital" in last
    same = week[0].splitlines()[0]
    assert "asked" not in same  # given and equal to the period valued
    default = str(backtested(flat, start="2019-01-07", end="2019-01-11")).splitlines()[0]
    assert "asked" not in default


# The details' `orders` line (3.9; T3.13d, #920 Decision 5).


def orders_of(*steps: Sequence[tuple[Any, ...]]) -> Any:
    """The result of a run, as far as `orders.counts` reads it: each step is the events of one
    session, as `(order_seq, kind, reason, qty, status after, price)`."""
    made = [
        types.SimpleNamespace(events=[(None, OrderEvent(s, k, r, q, Status[st], price=p))
                                      for s, k, r, q, st, p in events])
        for events in steps
    ]  # fmt: skip
    return types.SimpleNamespace(steps=made)


def test_orders_line_counts_halt_and_cash_trim_by_how_each_order_ended() -> None:
    """Decision 5's example, and a halt: A asks 100 and fills 100 (filled); B fills 60, is held
    back by the cap for 40 and expires (partial, `capacity 0/1`); C has 40 cut for cash at
    50,000 and fills the other 60 (partial, and `insufficient_cash 1, 2,000,000 KRW`); D is
    halted, then expires with nothing filled (expired, `halted 1/0`); E is rejected (none of
    the four)."""
    new = [(n, "ACCEPTED", None, 100, "ACCEPTED", float("nan")) for n in range(5)]
    day = [
        (0, "fill", None, 100, "FILLED", 1.0),
        (1, "fill", None, 60, "PARTIALLY_FILLED", 1.0),
        (1, "blocked", "capacity", 40, "PARTIALLY_FILLED", float("nan")),
        (1, "EXPIRED", "day_end", 40, "EXPIRED", float("nan")),  # the expiry keeps the cause
        (2, "fill", None, 60, "PARTIALLY_FILLED", 1.0),
        (2, "qty_cancelled", "insufficient_cash", 40, "CANCELLED", 50_000.0),
        (3, "blocked", "halted", 100, "ACCEPTED", float("nan")),
        (3, "EXPIRED", "day_end", 100, "EXPIRED", float("nan")),
        (4, "REJECTED", "no_instrument", 0, "REJECTED", float("nan")),
    ]
    got = orders.counts(orders_of(new, day))
    assert {
        k: got[k] for k in ("filled", "partial", "expired", "cancelled", "rejected", "open")
    } == {"filled": 1, "partial": 2, "expired": 1, "cancelled": 0, "rejected": 1, "open": 0}
    assert got["insufficient_cash"] == {"orders": 1, "amount": 2_000_000.0}
    assert got["not_filled"] == {
        "capacity": [0, 1],
        "halted": [1, 0],
        "insufficient_cash": [0, 1],
        "no_instrument": [1, 0],  # E's rejection is a reason too (5.6.2's table)
    }  # u / p
    assert orders.line(got, "KRW") == (
        "filled 1 · partial 2 · expired 1 · cancelled 0 (insufficient_cash 1, 2,000,000 KRW)"
        " · not filled: capacity 0/1, halted 1/0, insufficient_cash 0/1, no_instrument 1/0"
        " · ψ-bound fills 0/3 · suppressed: small 0, band 0"
    )  # fmt: skip


def test_orders_line_leaves_out_a_decision_of_no_order() -> None:
    """#921 Decisions, 7: a ruined sleeve's `order_suppressed` belongs to no order, so it is
    not a cancelled order, nor an (order, session) pair of its reason."""
    ruined = [(-1, "order_suppressed", "ruined", 0, "CANCELLED", float("nan"))]
    got = orders.counts(orders_of([(0, "fill", None, 5, "FILLED", 1.0)], ruined))
    assert (got["filled"], got["cancelled"], got["not_filled"]) == (1, 0, {})
    # 5.6.7: the intents the small-order filter and the band did not make are counted on the
    # line's `suppressed` part, and as no order.
    held = [(-1, "order_suppressed", why, 0, "CANCELLED", float("nan"))
            for why in ("small", "band", "small")]  # fmt: skip
    got = orders.counts(orders_of(held))
    assert (got["cancelled"], got["not_filled"], got["suppressed"]) == (
        0, {}, {"small": 2, "band": 1})  # fmt: skip
    assert orders.line(got, "KRW").endswith(" · suppressed: small 2, band 1")


def test_orders_line_names_the_five_largest_reasons_and_none_when_all_filled() -> None:
    """3.9: `not filled` lists at most five names, the largest first (ties by name), and reads
    `none` when every order filled; a run that ordered nothing reads zeros."""
    names = ["halted", "missing_bar", "no_trade", "no_open", "limit_up", "limit_down"]
    steps = [[(n, "blocked", name, 1, "ACCEPTED", 1.0) for n, name in enumerate(names)],
             [(0, "blocked", "halted", 1, "ACCEPTED", 1.0)]]  # fmt: skip
    got = orders.counts(orders_of(*steps))
    shown = orders.line(got, "KRW").split("not filled: ")[1].split(" · ")[0]
    assert shown == "halted 2/0, limit_down 1/0, limit_up 1/0, missing_bar 1/0, no_open 1/0"
    nothing = orders.line(orders.counts(orders_of()), "KRW")
    assert nothing == (
        "filled 0 · partial 0 · expired 0 · cancelled 0 (insufficient_cash 0, 0 KRW)"
        " · not filled: none · ψ-bound fills 0/0 · suppressed: small 0, band 0"
    )  # fmt: skip


def test_the_orders_line_of_a_run_is_read_from_its_manifest(moving: Path, project: Path) -> None:
    """The details' `orders` line of a real run (moving prices, a capital too small for every
    buy): cash cut some orders, and the line is the manifest's `data.orders`, nothing else."""
    given = {"defaults": {"capital": 10_000_000, "start": "2019-01-07", "end": "2019-03-28"}}
    done = backtested(moving, settings=given)
    found = done.manifest["data"]["orders"]
    assert found["insufficient_cash"]["orders"] > 0
    assert found["not_filled"]["insufficient_cash"]
    line = next(x for x in done.details().splitlines() if x.startswith("orders"))
    assert line.split(maxsplit=1)[1].strip() == orders.line(found, "KRW")
    assert "n/a" not in line  # the place is built


def test_a_halted_session_is_counted_under_halted(
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """5.6.5: a session whose bars say `halted` blocks the order due on it; the line counts the
    (order, session) pair under `halted`."""
    root = tmp_path / "halted"
    shutil.copytree(flat, root)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in data["datasets"]:
        if dataset["name"] != "bars_1d":
            continue
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            day = table["session_date"].to_pylist()
            was = table["obs_status"].to_pylist()
            # the monthly decision of 31 January fills at the open of 1 February
            gone = dt.date(2019, 2, 1)
            status = ["halted" if d == gone else s for d, s in zip(day, was, strict=True)]
            at = table.schema.get_field_index("obs_status")
            pq.write_table(table.set_column(at, "obs_status", pa.array(status)), part)
            f.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    # one decision in the window, so that no newer decision replaces the orders the same
    # session: that session's reason is then the halt, not `replaced`
    once = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                       rebalance=nx.monthly(), portfolio=nx.top(2))  # fmt: skip
    window = {"start": "2019-01-07", "end": "2019-02-08"}
    given = {"defaults": window, "data": {"path": str(root)}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        done: Any = run_backtest(once, given, {})
    found = done.manifest["data"]["orders"]
    assert found["not_filled"] == {"halted": [2, 0]}  # the two orders, that one session
    assert (found["filled"], found["partial"], found["cancelled"]) == (2, 0, 0)  # filled next day


# Prices that are not positive (4.4, #874; G-129, 3.9 rule 10).


def priced(flat: Path, tmp_path: Path, name: str, **cells: float) -> Path:
    """A copy of `flat` whose first bar on 2019-01-09 has `cells` (a column and its price)."""
    root = tmp_path / name
    shutil.copytree(flat, root)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in (d for d in data["datasets"] if d["name"] == "bars_1d"):
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            at = table["session_date"].to_pylist().index(dt.date(2019, 1, 9))
            for column, price in cells.items():
                values = table[column].to_pylist()
                values[at] = price
                field = table.schema.get_field_index(column)
                made = pa.array(values, table.schema.field(field).type)
                table = table.set_column(field, column, made)
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def read_prices(root: Path) -> tuple[Any, list[str]]:
    """The run of a daily top-2 week over `root`, and the E30 messages about prices."""
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    window = {"start": "2019-01-07", "end": "2019-01-11"}
    given = {"defaults": window, "data": {"path": str(root)}}
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        done = run_backtest(strategy, given, {"n": 3})
    return done, [str(w.message) for w in seen if "not positive" in str(w.message)]


def test_G129_first_screen_counts_prices_not_positive(  # noqa: N802 - plan T3.13d's name
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """G-129 (a): one bar whose `close` and `low` are 0 (two such prices) is counted as one,
    `price_zero`, in `data.no_price`; one E30 says it; the headline's `data` line reads
    `prices not positive 1` and `rows dropped 0`; the run is not stopped. (b): a bar whose
    `open` and `low` are -1 is `price_negative`, counted once. No such bar: no key, no words."""
    done, said = read_prices(priced(flat, tmp_path, "a", close=0.0, low=0.0))
    assert done.manifest["data"]["no_price"] == [
        {"dataset": "bars_1d", "cause": "price_zero", "count": 1}
    ]
    assert len(said) == 1
    assert "1 bars with a price that is not positive read as no price" in said[0]
    assert "(bars_1d: zero 1, negative 0)" in said[0]
    line = next(x for x in str(done).splitlines() if x.startswith("data "))
    assert " · rows dropped 0 · prices not positive 1 · delisted " in line
    zero_line = next(x for x in str(run(flat)).splitlines() if x.startswith("data "))
    assert "prices not positive" not in zero_line  # left out when p = 0

    other, said_b = read_prices(priced(flat, tmp_path, "b", open=-1.0, low=-1.0))
    assert other.manifest["data"]["no_price"] == [
        {"dataset": "bars_1d", "cause": "price_negative", "count": 1}
    ]
    assert len(said_b) == 1
    assert "no_price" not in run(flat).manifest["data"]  # none: absent


def test_first_screen_warnings_is_the_number_of_lines_of_run_warnings(
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """3.9 `warnings {n} (run.warnings)`, 6.6 (c), #920 decision 7: the E30 a run says is a
    line `E30 {what}` of `run.warnings` and 1 of `data.warnings`'s `E30`; the first screen's
    `n` and the details' are `len(run.warnings)`. A run that said nothing has none."""
    quiet = run(flat)
    assert quiet.warnings == ()
    assert "warnings" not in quiet.manifest  # no list for no line
    assert quiet.manifest["data"]["warnings"] == {}
    assert " · warnings 0 · " in str(quiet)

    done, _ = read_prices(priced(flat, tmp_path, "w", close=0.0))
    assert len(done.warnings) == 1
    assert done.warnings[0].startswith("E30 1 bars with a price that is not positive")
    assert done.manifest["data"]["warnings"] == {"E30": 1}
    assert " · warnings 1 · " in str(done)
    assert "warnings 1 (run.warnings)" in done.details()


def test_prices_not_positive_are_counted_by_every_read_of_bars(
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """4.4 (#874): a pipeline run records `data.no_price` and says one E30 too, and a backtest
    counts a bar its signal reads (`open` is read by the backtest's own view; `high` only by
    the signal), the same bar once when two reads see it."""
    root = priced(flat, tmp_path, "h", high=0.0)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        made = nx.run_pipeline(nx.Pipeline({"h": nx.Price.high.latest}), start="2019-01-07",
                               end="2019-01-11", snapshot=str(root), save=True)  # fmt: skip
    assert made.run_id is not None
    manifest = json.loads((project / "runs" / made.run_id / "manifest.json").read_text())
    assert manifest["data"]["no_price"] == [
        {"dataset": "bars_1d", "cause": "price_zero", "count": 1}
    ]
    assert len([w for w in seen if "not positive" in str(w.message)]) == 1
    assert manifest["data"]["warnings"] == {"E30": 1}  # the pipeline's run says it too
    assert len(manifest["warnings"]) == 1
    both = priced(flat, tmp_path, "both", open=0.0, high=0.0)  # `open` also read by the view
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.high.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    given = {"defaults": {"start": "2019-01-07", "end": "2019-01-11"},
             "data": {"path": str(both)}}  # fmt: skip
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        done: Any = run_backtest(strategy, given, {"n": 3})
    assert done.manifest["data"]["no_price"] == [
        {"dataset": "bars_1d", "cause": "price_zero", "count": 1}
    ]  # one bar, read twice


# The details' `checks` line and `data` line's dropped bars (3.9; 4.4 step 5; #920 Decision 8).


def read_at(root: Path, verify: str) -> Any:
    """The run of a daily top-2 week over `root` with `[data] verify = {verify}`."""
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    window = {"start": "2019-01-07", "end": "2019-01-11"}
    given = {"defaults": window, "data": {"path": str(root), "verify": verify}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return run_backtest(strategy, given, {"n": 3})


def lined(text: str, start: str) -> list[str]:
    return [x for x in text.splitlines() if x.startswith(start)]


def test_checks_line_names_rows_not_checked(flat: Path, project: Path, moving: Path) -> None:
    """3.9 `checks` (#920 Decision 8): below `verify = full` the details say how many datasets
    of the package hold rows that were not read, the first two by name, `, …` for a third;
    the first screen does not carry it; at `full` there is no line. The line's own wording
    for one, two and three datasets is checked on the line's function."""
    tds = json.loads((flat / "tds.json").read_text(encoding="utf-8"))
    held = sorted(d["name"] for d in tds["datasets"] if sum(f["rows"] for f in d["files"]))
    assert len(held) > 2
    want = (f"checks       verify = manifest · rows not checked in {len(held)} datasets "
            f"({held[0]}, {held[1]}, …) · nexusbt doctor --full checks them")  # fmt: skip
    seen = read_at(flat, "manifest")
    assert lined(seen.details(), "checks") == [want]
    assert "checks " not in str(seen).replace("lines not built", "")  # not on the first screen
    assert lined(read_at(flat, "schema").details(), "checks")[0].startswith(
        "checks       verify = schema · rows not checked in "
    )
    assert not lined(read_at(moving, "full").details(), "checks")  # `full` reads every row
    from nexusbt.api._details import _checks

    some = {"unchecked": ["TDS-S001"], "check_level": "manifest"}
    for names, shown in ((["a"], "1 dataset (a)"), (["a", "b"], "2 datasets (a, b)"),
                         (["a", "b", "c"], "3 datasets (a, b, …)")):  # fmt: skip
        got = _checks({"data": some | {"unchecked_datasets": names}})
        assert got == [f"checks       verify = manifest · rows not checked in {shown}"
                       " · nexusbt doctor --full checks them"]  # fmt: skip
    assert _checks({"data": some | {"unchecked": []}}) == []  # nothing was left unchecked
    assert _checks({"data": some}) == []  # a run saved before the line has no names to give
    assert _checks({"data": some | {"unchecked_datasets": []}}) == []  # no dataset has a row


def test_assumptions_count_the_inferred_calendar_rows(
    flat: Path, week: tuple[str, str], project: Path, tmp_path: Path
) -> None:
    """3.9 `assumptions`, 4.4 step 5 (#884): a calendar that has rows inferred from bar dates
    says how many sessions are inferred and from which date to which, over those rows only;
    a calendar with none says nothing of it."""
    root = tmp_path / "inferred"
    shutil.copytree(flat, root)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    ((entry,),) = (d["files"] for d in data["datasets"] if d["name"] == "calendar_sessions")
    part = root / entry["path"]
    table = pq.read_table(part)
    rows = table.to_pylist()
    ours = sorted((r["session_date"], i) for i, r in enumerate(rows)
                  if r["calendar_id"] == data["markets"]["KR"]["calendar_id"])  # fmt: skip
    for _, i in ours[10:13]:  # the middle of the calendar, neither end
        rows[i].update(source="inferred_from_bar_dates", is_half_day=None)
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), part)
    entry.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)

    first, last = ours[10][0], ours[12][0]
    want = (
        f"calendar KR inferred from bar dates (3 sessions, {first}..{last}): not compared "
        "with an exchange calendar; a day with no bar for any instrument cannot be seen"
    )
    (line,) = lined(backtested(root).details(), "assumptions")
    assert f" · {want}" in line
    assert "inferred from bar dates" not in week[1]


def test_headline_repeats_the_numbers_of_the_details(project: Path, long: Path) -> None:
    """3.9 rule 1: the headline's CAGR, maximum drawdown, Sharpe and turnover are the numbers
    the details print, to the digit, over a period of more than a year."""
    done = backtested(long, "KR", None, start="2018-01-08", end="2019-03-22")
    head, text = str(done), done.details()

    def one(pattern: str, where: str) -> str:
        (found,) = re.findall(pattern, where, flags=re.MULTILINE)
        return str(found)

    assert one(r"^CAGR\s+(\S+)", text) == one(r"^return\s+CAGR (\S+)", head) != "n/a"
    assert one(r"^max drawdown\s+(\S+)", text) == one(r"max drawdown (\S+)", head)
    assert one(r"^Sharpe\s+(\S+)", text) == one(r"^trust\s+Sharpe (\S+) ±", head)
    assert one(r"^turnover / year\s+(\S+)", text) == one(r"turnover (\S+?)/yr", head)


def test_first_screen_thin(flat: Path, project: Path) -> None:
    """3.9 rules 1 and 5 on the thin backtest: the details keep every line of the template in
    its order, and the same run prints the same screen, headline and details, with no clock
    time, path or host name in them (INV-09)."""
    import socket

    done = backtested(flat)
    text = done.details()
    template = ["data ", "period ", "execution ", "benchmark ", "assumptions ", "overridden ",
                "checks ", "CAGR", "vol", "Sharpe", "max drawdown", "under one year",
                "gross · benchmark", "turnover / year", "cost drag / year", "cost sensitivity",
                "holdings (median)", "vs benchmark", "target gap (median)", "signal-weight corr",
                "exits while held", "hypothetical exits", "orders", "dividends",
                "PSR(0) / DSR / MinTRL", "family", "evaluation research data",
                "warnings "]  # fmt: skip
    rows = text.splitlines()[1:]
    at = [next(i for i, row in enumerate(rows) if row.startswith(first)) for first in template]
    assert at == sorted(at)
    assert text == done.details()
    assert str(done) == str(done)
    for shown in (str(done), text):
        assert str(flat) not in shown
        assert socket.gethostname() not in shown
        assert not re.search(r"\b\d\d:\d\d:\d\d\b", shown)  # no clock time


def with_extra_bars(flat: Path, tmp_path: Path, name: str) -> Path:
    """A copy of `flat` with two more daily bars: one of an instrument `instruments` lacks
    and one on a Saturday inside the calendar's span (4.4 step 5)."""
    root = tmp_path / name
    shutil.copytree(flat, root)
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in (d for d in data["datasets"] if d["name"] == "bars_1d"):
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            first = next(r for r in table.to_pylist() if r["session_date"] == dt.date(2019, 1, 9))
            extra = [{**first, "instrument_id": "KR:T09999"},
                     {**first, "session_date": dt.date(2019, 1, 5)}]  # fmt: skip
            made = pa.Table.from_pylist([*table.to_pylist(), *extra], schema=table.schema)
            pq.write_table(made, part)
            f.update(bytes=part.stat().st_size, rows=made.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def test_data_line_names_dropped_bars_only_when_not_zero(
    flat: Path, project: Path, tmp_path: Path
) -> None:
    """3.9, 4.4 step 5 (#866): the details' `data` line names the bars left out by cause, only
    when not zero, and the first screen's `rows dropped {n}` is their number."""
    quiet = read_at(flat, "manifest")
    assert " dropped bars" not in lined(quiet.details(), "data ")[0]
    assert " · rows dropped 0 · " in str(quiet)

    loud = read_at(with_extra_bars(flat, tmp_path, "x"), "manifest")
    first = lined(loud.details(), "data ")[0]
    assert " · dropped bars: not a session 1, unknown instrument 1 · code " in first
    assert " · rows dropped 2 · " in str(loud)


def test_a_bps_run_books_its_cost_and_says_so(moving: Path, project: Path) -> None:
    """5.6.8 `bps`, #1085 Decisions, 2 and 8: each fill's cost, half up to the won, is its
    row's `bps_cost_minor` in `orders.parquet`, a `cost` row of its chain in
    `account_events.parquet` and the day's `cost_bps` in `daily.parquet`, whose bridge closes;
    the first screen, the details and the manifest name the user's bp."""
    days = {"start": "2019-01-07", "end": "2019-01-11"}
    given: dict[str, dict[str, Any]] = {
        "defaults": days, "data": {"path": str(moving)}, "execution": UNCAPPED,
        "costs": {"profile": "bps", "bps": {"KR": {"buy": 5, "sell": 25}}},
    }  # fmt: skip
    with warnings.catch_warnings():  # the package has no data root: E30, `retention`
        warnings.filterwarnings("ignore", message="DataProfileWarning")
        warnings.filterwarnings("ignore", message=".*no entry file")
        done = run_backtest(strategy(), given, {})
    assert done.path is not None
    assert done.manifest is not None
    fills = [r for r in pq.read_table(done.path / "orders.parquet").to_pylist()
             if r["event_kind"] == "fill"]  # fmt: skip
    assert {r["side"] for r in fills} == {"buy", "sell"}  # the top two change
    for r in fills:  # half up: a cost of 249.5 won is booked 250
        rate = 5 if r["side"] == "buy" else 25
        unrounded = r["fill_qty"] * r["fill_price"] * rate / 1e4
        assert r["cost_unrounded"] == pytest.approx(unrounded)
        assert r["bps_cost_minor"] == int(np.floor(unrounded + 0.5))
        assert r["commission_minor"] == r["tax_minor"] == r["other_cost_minor"] == 0
    events = pq.read_table(done.path / "account_events.parquet").to_pylist()
    costs = {r["event_chain_id"]: r["amount_minor"] for r in events if r["kind"] == "cost"}
    assert costs == {r["event_id"]: -r["bps_cost_minor"] for r in fills if r["bps_cost_minor"]}
    unrounded = {r["event_id"]: r["cost_unrounded"] for r in fills}
    for before, row in itertools.pairwise(events):  # each right after its fill_cash
        if row["kind"] == "cost":
            assert (before["kind"], before["event_chain_id"]) == (
                "fill_cash",
                row["event_chain_id"],
            )
            assert row["cash_after_minor"] == before["cash_after_minor"] + row["amount_minor"]
            assert row["amount_unrounded"] == pytest.approx(-unrounded[row["event_chain_id"]])
    daily = pq.read_table(done.path / "daily.parquet")
    assert sum(daily["cost_bps"].to_pylist()) == sum(r["bps_cost_minor"] for r in fills) > 0
    said = "your bps(5, 25) · statutory charges not booked (no verified row)"
    assert f"costs     {said} · turnover " in str(done)
    assert f"· costs {said} · markets " in done.details()
    assert said in done.manifest["assumptions"]
    off = {"cost_profile": "bps", "bps": {"buy": 5.0, "sell": 25.5}, "statutory": False}
    assert booked_costs(off, statutory_said(off, "KR", None, ())) == (
        "your bps(5, 25.5) · statutory charges not booked ([costs] statutory = false)")  # fmt: skip
