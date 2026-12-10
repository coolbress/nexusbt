"""Spec 5.6.15's `zipline` preset in the session loop (T3.15a, #923): the fill's price, the
quantity's truncation, negative cash and zero-volume tradability. Two instruments X and Y in won;
every expected number is written by hand from 5.6.15's table."""

from __future__ import annotations

import datetime as dt
import json
import math
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.accounting import AccountState
from nexusbt.api import _knobs
from nexusbt.api._prepare import prepare
from nexusbt.api._run import run_backtest
from nexusbt.cli.main import main
from nexusbt.config import Config, _load_layers, _manifest_settings
from nexusbt.config._places import Place
from nexusbt.config._presets import ZIPLINE as ZIPLINE_KEYS
from nexusbt.contracts import (
    CapabilityError,
    ConfigError,
    ExecutionAtPolicy,
    Phase,
    SessionInputs,
)
from nexusbt.data import CapabilityRequest, DataConfig, Snapshot, market_view, open_snapshot
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution._feed import Feed
from nexusbt.execution._knobs import ZIPLINE_ONLY, refuse_unapplied
from nexusbt.execution._orders import Side
from nexusbt.execution._sizing import target_shares, truncated_shares
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes

pytestmark = pytest.mark.unit
#: The preset's knobs this file reads: the close fill, 5 bp, `int()` and cash below 0.
ZIPLINE = SimConfig(at=ExecutionAtPolicy.CLOSE, slippage_bps=5.0,
                    sizing_rounding="trunc_toward_zero", cash_negative_allowed=True)  # fmt: skip


def session(n: int, opens: list[float], closes: list[float],
            weight: list[float] | None = None) -> SessionInputs:  # fmt: skip
    target = None if weight is None else np.array(weight)
    traded = np.array([10.0, 10.0])
    return SessionInputs(n, np.array(opens), np.array(closes), np.array(closes),
                         np.ones(2, np.int64), 0, target, volume=traded)  # fmt: skip


def fills(result: StepResult) -> list[tuple[Phase, int, float, int]]:
    return [(p, e.qty, round(e.price, 6), e.cash_minor)
            for p, e in result.events if e.kind == "fill"]  # fmt: skip


def test_a_decision_fills_at_the_next_sessions_close_with_5bp() -> None:
    # D: close 100, half of 1,000,000 won: int(500,000 / 100) = 5,000 shares.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [0.5, 0]), ZIPLINE)  # fmt: skip
    assert fills(d) == []  # not at D's close
    # D+1: open 90, close 120. The buy fills at 120 x 1.0005, the quantity D's, not re-sized.
    next_ = step_session(d.state, session(2, [90, 50], [120, 50]), ZIPLINE)
    assert fills(next_) == [(Phase.CLOSE_FILL, 5_000, 120.06, -600_300)]
    assert next_.state.cash_minor == 399_700


def test_quantity_is_cut_toward_zero_at_the_decisions_close() -> None:
    # 500,000 / 300 = 1,666.67 -> 1,666; a short target toward 0 too, -1,666.
    weight, price = np.array([0.5, -0.5]), np.array([300.0, 300.0])
    none = np.zeros(2, np.int64)
    assert truncated_shares(weight, 1_000_000, price, none, 0).tolist() == [1_666, -1_666]
    # 0.57 x 100,000 / 1,000 = 56.99999999999999 is within 0.0001 of 57, so 57, as zipline's
    # `round_order` takes it (#924 Decisions, 6) and as `floor_lot`'s tolerance (5.6.1) does.
    weight, price = np.array([0.57, 0]), np.array([1_000.0, 1_000.0])
    lot = np.ones(2, np.int64)
    floored = target_shares(weight, 100_000, price, lot, 0)
    cut = truncated_shares(weight, 100_000, price, none, 0)
    assert (cut.tolist(), floored.tolist()) == ([57, 0], [57, 0])
    # In the loop: the order carries the cut quantity.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [300, 50], [300, 50], [0.5, 0]), ZIPLINE)  # fmt: skip
    assert d.state.order_requested_qty.tolist() == [1_666]


def test_the_order_is_cut_not_the_target() -> None:
    # #924 Decisions, 6: 10 held, target 0.1 x 101,619,200 / 1,426,300 = 7.1247. The order
    # 7.1247 - 10 = -2.875 is cut toward 0, -2: 8 are kept, not the 7 of `int(target)`.
    # 9 held at 1,159,000: 8.767 - 9 = -0.233 is no order. Short: -7.1247 + 10 = 2.875 -> 2.
    weight = np.array([0.1, 0.1, -0.1])
    price = np.array([1_426_300.0, 1_159_000.0, 1_426_300.0])
    held = np.array([10, 9, -10])
    assert truncated_shares(weight, 101_619_200, price, held, 0).tolist() == [8, 9, -8]
    # An instrument out of the targets is sold whole, whatever its price.
    out = np.array([0.0, 0.0, 0.0])
    assert truncated_shares(out, 101_619_200, price, held, 0).tolist() == [0, 0, 0]
    # In the loop: the order is a sale of 2.
    ten = np.array([10, 0], np.int64)  # 10 x 1,426,300 + 87,356,200 = 101,619,200
    start = replace(AccountState.start(2, 87_356_200), qty=ten, sellable_qty=ten)
    d = step_session(start,
                     session(1, [1_426_300, 50], [1_426_300, 50], [0.1, 0]), ZIPLINE)  # fmt: skip
    assert d.state.order_requested_qty.tolist() == [2]
    assert d.state.order_side.tolist() == [Side.SELL]


def test_an_order_within_a_ten_thousandth_of_an_integer_is_that_integer() -> None:
    # zipline 3.2.1's `round_order`: 399,995 / 100,000 = 3.99995 is 4, as `round_if_near_integer`
    # (1e-4) takes it; 3.9998 is 0.0002 away, cut to 3. Toward 0 on a sale too: -3.99995 is -4.
    price, none = np.array([100_000.0]), np.zeros(1, np.int64)
    assert truncated_shares(np.array([1.0]), 399_995, price, none, 0).tolist() == [4]
    assert truncated_shares(np.array([1.0]), 399_980, price, none, 0).tolist() == [3]
    assert truncated_shares(np.array([1.0]), 5, price, np.array([4]), 0).tolist() == [0]


def test_cash_below_zero_cuts_no_order() -> None:
    # All of 1,000,000 won at 100: 10,000 shares. The close is then 120: 1,200,600 is taken.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [1.0, 0]), ZIPLINE)  # fmt: skip
    half = session(2, [100, 50], [120, 50], [0.5, 0.5])
    one = step_session(d.state, half, ZIPLINE)
    assert fills(one) == [(Phase.CLOSE_FILL, 10_000, 120.06, -1_200_600)]
    assert [e.kind for _, e in one.events] == ["ACCEPTED", "fill"]
    assert (one.state.cash_minor, one.value_minor) == (-200_600, 999_400)
    # V = 999,400: X's order 499,700 / 120 - 10,000 = -5,835.83 is cut to -5,835 (#924
    # Decisions, 6), Y's 499,700 / 50 = 9,994. The sell fills at 120 x 0.9995; the buy at
    # 60 x 1.0005, in full though the cash does not cover it.
    two = step_session(one.state, session(3, [100, 50], [120, 60]), ZIPLINE)
    assert fills(two) == [(Phase.CLOSE_FILL, 5_835, 119.94, 699_850),
                          (Phase.CLOSE_FILL, 9_994, 60.03, -599_940)]  # fmt: skip
    assert two.state.cash_minor == -100_690
    # A buy with cash already below 0 and no sale before it: X stays at 10,000
    # (int(1.2008 x 999,400 / 120)), Y is int(0.1 x 999,400 / 50) = 1,998.
    more = step_session(d.state, session(2, [100, 50], [120, 50], [1.2008, 0.1]), ZIPLINE)
    assert more.state.cash_minor == -200_600
    bought = step_session(more.state, session(3, [100, 50], [120, 60]), ZIPLINE)
    assert fills(bought) == [(Phase.CLOSE_FILL, 1_998, 60.03, -119_940)]
    assert bought.state.cash_minor == -320_540


#: The preset's tradability beside the knobs above: zero volume blocks, nothing else does.
ZERO_VOLUME = replace(ZIPLINE, tradability_rules="zero_volume_only")
#: `obs_status` codes (`SessionInputs`).
TRADED, NO_TRADE, HALTED, MISSING = range(4)


def due(close: float, volume: float, state: int = TRADED, flag: bool = False,
        config: SimConfig = ZERO_VOLUME) -> StepResult:  # fmt: skip
    """D decides half of 1,000,000 won into X at 100; D+1, X's bar as given."""
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [0.5, 0]), config)  # fmt: skip
    day = replace(session(2, [close, 50], [close, 50]), volume=np.array([volume, 10.0]),
                  obs_status=np.array([state, TRADED], np.int8),
                  halted_full_day=np.array([flag, False]))  # fmt: skip
    return step_session(d.state, day, config)


def test_zero_volume_on_the_fill_day_blocks_and_the_order_carries() -> None:
    # Decision 2026-12-05, #923: `blocked(no_trade)`, whatever the bar's state says.
    for state in (TRADED, NO_TRADE, HALTED):
        blocked = due(120, 0, state)
        assert [(e.kind, e.reason, e.qty) for _, e in blocked.events] == [
            ("ACCEPTED", None, 0), ("blocked", "no_trade", 5_000)], state  # fmt: skip
        assert (blocked.state.cash_minor, int(blocked.state.order_remaining_qty[0])) == (
            1_000_000, 5_000)  # fmt: skip
    # The next session has volume: the order fills there, at its close.
    after = replace(session(3, [100, 50], [130, 50]), volume=np.array([1.0, 1.0]))
    done = step_session(due(120, 0).state, after, ZERO_VOLUME)
    assert fills(done) == [(Phase.CLOSE_FILL, 5_000, 130.065, -650_325)]


def test_only_zero_volume_blocks() -> None:
    # 5.6.15: halt rules off. A priced bar with volume fills whatever its state or flag.
    filled = [(Phase.CLOSE_FILL, 5_000, 120.06, -600_300)]
    for state, flag in ((NO_TRADE, False), (HALTED, False), (MISSING, False), (TRADED, True)):
        assert fills(due(120, 7, state, flag)) == filled, (state, flag)
    # A volume that is not given is not 0: not `no_trade`. Under the preset's same-bar cap a
    # tenth of it cannot be computed, so nothing fills and the order carries over,
    # `blocked(capacity_unknown)` (#1171 Decisions, 2).
    capped = replace(ZERO_VOLUME, capacity_basis="same_bar_volume")
    unknown = due(120, math.nan, config=capped)
    assert [(e.kind, e.reason, e.qty) for _, e in unknown.events][-1] == (
        "blocked", "capacity_unknown", 5_000)  # fmt: skip
    # The default rules read the state, not the volume.
    default = replace(ZIPLINE, tradability_rules="on")
    assert fills(due(120, 0, config=default)) == filled
    assert [e.reason for _, e in due(120, 7, HALTED, config=default).events][-1] == "halted"


def test_a_bar_without_price_and_volume_blocks_and_the_order_carries() -> None:
    # Decision 4 (2026-12-05, #923): `missing_bar`, or `halted` where the row is marked so.
    for state, reason in ((MISSING, "missing_bar"), (TRADED, "missing_bar"), (HALTED, "halted")):
        blocked = due(math.nan, math.nan, state)
        assert [(e.kind, e.reason, e.qty) for _, e in blocked.events] == [
            ("ACCEPTED", None, 0), ("blocked", reason, 5_000)], state  # fmt: skip
        assert blocked.state.cash_minor == 1_000_000
    # D+2 has a price and a volume: the order fills there, at its close.
    after = replace(session(3, [100, 50], [130, 50]), volume=np.array([1.0, 1.0]))
    done = step_session(due(math.nan, math.nan, MISSING).state, after, ZERO_VOLUME)
    assert fills(done) == [(Phase.CLOSE_FILL, 5_000, 130.065, -650_325)]
    # The day's halt flag is a halt rule, and not read: the row's own mark alone is.
    flagged = due(math.nan, math.nan, MISSING, flag=True)
    assert [e.reason for _, e in flagged.events][-1] == "missing_bar"
    # A volume of 0 stays `no_trade` (decision 1), a price or none.
    assert [e.reason for _, e in due(math.nan, 0, HALTED).events][-1] == "no_trade"


def test_a_bar_with_a_close_and_no_open_stays_no_open() -> None:
    # It gives a price: in the open phase the order waits for an open (5.6.2's `no_open`).
    at_open = replace(ZERO_VOLUME, at=ExecutionAtPolicy.OPEN)
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [0.5, 0]), at_open)  # fmt: skip
    day = replace(session(2, [math.nan, 50], [100, 50]), volume=np.array([math.nan, 10.0]))
    assert [e.reason for _, e in step_session(d.state, day, at_open).events][-1] == "no_open"


def test_a_bar_with_volume_and_no_price_is_close_not_positive() -> None:
    # No other reason is recorded in its place (decision 4): a bar with a volume is neither
    # `halted` nor `missing_bar` under the preset, its state not read (#1086 Decisions, 1).
    for close, state in ((math.nan, TRADED), (0.0, TRADED), (-1.0, TRADED), (math.nan, HALTED)):
        result = due(close, 7, state)
        assert [e.reason for _, e in result.events][-1] == "close_not_positive"
        assert result.state.order_remaining_qty.tolist() == [5_000]  # carried over


def opened_tiny(path: Path, *degrade: str) -> tuple[Snapshot, list[dt.date]]:
    root = make_snapshot(path, preset="tiny", markets=("KR",), degrade=list(degrade))
    needed = CapabilityRequest(frozenset({"backtest"}))
    opened = open_snapshot(DataConfig(path=root), required=needed)
    return opened, opened.calendar("KR").dates.astype("datetime64[D]").tolist()


def test_a_run_without_the_preset_reads_no_volume(tmp_path: Path) -> None:
    # A package whose bars hold no volume backtests as before; the preset's rule cannot.
    opened, days = opened_tiny(tmp_path / "s", "no_volume")
    assert market_view(opened, "KR", days[0], days[-1]).volume is None
    with pytest.raises(CapabilityError, match=r"Price\.volume is not in snapshot"):
        market_view(opened, "KR", days[0], days[-1], volume=True)


def test_the_runner_gives_the_loop_the_bars_volume(tmp_path: Path) -> None:
    opened, days = opened_tiny(tmp_path / "s")
    view = market_view(opened, "KR", days[0], days[-1], volume=True)
    block = opened.market_block("KR", ("volume",), opened.calendar("KR").dates)
    assert view.volume is not None
    np.testing.assert_array_equal(view.volume, block.values["volume"])
    assert np.nansum(view.volume) > 0
    given = Feed(view).inputs(view.first, AccountState.start(len(view.instruments), 1)).volume
    assert given is not None
    np.testing.assert_array_equal(given, view.volume[0])


def test_zero_volume_only_refuses_what_it_cannot_read() -> None:
    with pytest.raises(ValueError, match="tradability_rules is 'off'"):
        SimConfig(tradability_rules="off")
    # A session built without volumes is an engine bug, not a bar that trades.
    bare = replace(session(1, [100, 50], [100, 50]), volume=None)
    with pytest.raises(AssertionError, match="zero_volume_only without volumes"):
        step_session(AccountState.start(2, 1_000_000), bare, ZERO_VOLUME)


def lagged(root: Path, start: str, lag: int, end: str = "2020-01-10") -> Path:
    """A daily top-2-by-close backtest, by the knob's value, which no setting gives yet: the
    run's folder."""
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(2))  # fmt: skip
    given = {"defaults": {"start": start, "end": end}, "data": {"path": str(root)}}
    knobs = _knobs.loop_knobs
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_knobs, "loop_knobs",
                      lambda c, m: replace(knobs(c, m), information_lag_sessions=lag))  # fmt: skip
        run = run_backtest(strategy, given, {})
    assert run.path is not None
    return run.path


def chosen(path: Path) -> dict[dt.date, list[tuple[str, float]]]:
    """Each decision's session with targets, and their names and scores."""
    found: dict[dt.date, list[tuple[str, float]]] = {}
    for row in pq.read_table(path / "targets.parquet").to_pylist():
        found.setdefault(row["session_date"], []).append((row["instrument_id"], row["score"]))
    return found


@pytest.mark.filterwarnings("ignore")  # the tiny package's data profile, no entry file
def test_the_signal_is_read_one_session_before_the_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    root = make_snapshot(tmp_path / "s", preset="tiny", markets=("KR",))
    plain = chosen(lagged(root, "2020-01-06", 0))
    late = chosen(lagged(root, "2020-01-07", 1))
    days = sorted(plain)
    assert sorted(late) == days[1:]  # the decisions keep their own sessions
    assert [late[day] for day in days[1:]] == [plain[day] for day in days[:-1]]
    assert [late[day] for day in days[1:]] != [plain[day] for day in days[1:]]


@pytest.mark.filterwarnings("ignore")
def test_the_datas_first_session_selects_nothing_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Decision 7 (2026-12-05, #923).
    monkeypatch.chdir(tmp_path)
    root = make_snapshot(tmp_path / "s", preset="tiny", markets=("KR",))
    dates = open_snapshot(DataConfig(path=root)).calendar("KR").dates.astype("datetime64[D]")
    first, second = (str(d) for d in dates[:2])
    run = lagged(root, first, 1, end=second)
    assert sorted(chosen(run)) == [dt.date.fromisoformat(second)]
    decided = pq.read_table(run / "daily.parquet")["valuation_date"].to_pylist()
    assert str(decided[0]) == first  # an empty decision: the run starts there
    only = lagged(root, first, 1, end=first)  # no decision with a signal row at all
    assert chosen(only) == {}
    # A calendar that starts before the data: the signal row lists no name.
    set_day(root, {"instruments": "listed_on"}, dt.date.fromisoformat(second))
    assert chosen(lagged(root, second, 1, end=second)) == {}


#: The columns a delisting's day is in.
DELISTED = {"instruments": "delisted_on", "delistings": "exit_date"}


def set_day(root: Path, columns: dict[str, str], day: dt.date, name: str | None = None) -> None:
    """Each dataset's column set to `day`, for `name`'s rows or all, hashes rewritten."""
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in data["datasets"]:
        column = columns.get(dataset["name"])
        for f in dataset["files"] if column else ():
            table = pq.read_table(part := root / f["path"])
            ids, olds = table["instrument_id"].to_pylist(), table[column].to_pylist()
            days = [day if name in (None, i) else old for i, old in zip(ids, olds, strict=True)]
            at = table.schema.get_field_index(column)
            kind = table.schema.field(at).type
            pq.write_table(table.set_column(at, column, pa.array(days, kind)), part)
            f.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("exit_date", ["2020-01-13", "2020-01-11"])  # a Monday, a Saturday
def test_a_name_not_listed_on_the_decisions_session_is_no_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_date: str
) -> None:
    # Decision 6 (2026-12-05, #923): its last session is Friday the 10th, whose close Monday's
    # decision reads. Without the rule the order was rejected on Tuesday, and, left on the
    # Saturday with Monday the run's first decision, the run stopped with an AssertionError.
    monkeypatch.chdir(tmp_path)
    gone = {"dataset": "delistings", "instrument_id": "KR:T00005", "exit_date": "2020-01-13",
            "exit_value_status": "observed", "ret_observed": 0.0,
            "ts_value_available": "2020-01-08T00:00:00+00:00"}  # fmt: skip
    root = make_snapshot(tmp_path / "s", preset="tiny", markets=("KR",), events=[gone])
    if exit_date != "2020-01-13":  # the generator takes a session only
        set_day(root, DELISTED, dt.date.fromisoformat(exit_date), "KR:T00005")
    run = lagged(root, "2020-01-13", 1, end="2020-01-15")
    before = chosen(lagged(root, "2020-01-10", 0, end="2020-01-10"))
    assert "KR:T00005" in [name for name, _ in before[dt.date(2020, 1, 10)]]
    monday = [name for name, _ in chosen(run)[dt.date(2020, 1, 13)]]
    assert len(monday) == 2  # the next in rank takes its place
    assert "KR:T00005" not in monday
    orders = pq.read_table(run / "orders.parquet").to_pylist()
    assert "KR:T00005" not in [o["instrument_id"] for o in orders]


def test_the_loop_sizes_a_lagged_decision_at_its_own_close() -> None:
    # 5.6.15: only the signal is a session older. 500,000 / 200, the decision day's close.
    config = replace(ZIPLINE, information_lag_sessions=1)
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [200, 50], [0.5, 0]), config)  # fmt: skip
    assert d.state.order_requested_qty.tolist() == [2_500]
    with pytest.raises(ValueError, match="information_lag_sessions is 2"):
        SimConfig(information_lag_sessions=2)


#: The run's own height naming the preset, and a project file that says otherwise.
NAMED = (Place.CLI, {"defaults": {"preset": "zipline"}})
FILE = ('[execution]\nat = "open"\nmax_bar_participation = 0.2\n[portfolio]\ntiebreak = "hash"\n'
        "[dividends]\nwithholding = {KR = 0.154}\n")  # fmt: skip


def settings(tmp_path: Path, text: str, *run: tuple[Place, Mapping[str, Any]]) -> Config:
    (path := tmp_path / "nexusbt.toml").write_text(text, encoding="utf-8")
    return _load_layers(path, run=run, markets=("KR",))


def replaced(config: Config) -> dict[str, tuple[Any, str, list[tuple[Any, str]]]]:
    """The manifest's `config_overrides`: each key's value, place and what it replaced."""
    found = _manifest_settings(config)["config_overrides"]
    return {o["key"]: (o["value"], o["place"], [(r["value"], r["place"]) for r in o["replaced"]])
            for o in found}  # fmt: skip


@pytest.mark.filterwarnings("ignore")
def test_knobs_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 5.6.15's rows and appendix C's zipline column, as a run of the preset resolves them.
    monkeypatch.chdir(tmp_path)
    root = make_snapshot(tmp_path / "s", preset="tiny", markets=("KR",))
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(2))  # fmt: skip
    given = {"defaults": {"preset": "zipline", "start": "2020-01-06", "end": "2020-01-10"},
             "data": {"path": str(root)}}  # fmt: skip
    got = prepare(strategy, given, {})  # no E18: what acts later is the preset's own
    expected = {
        "fill_model": "zipline-close-v1", "order_type": "market", "at": "close",
        "information_lag_sessions": 1, "max_age_sessions": None, "max_participation": 0.10,
        "capacity_basis": "same_bar_volume", "tradability_rules": "zero_volume_only",
        "unknown_tradability": "assume_tradable", "cash_negative_allowed": True,
        "sizing_rounding": "trunc_toward_zero", "cash_allocation": "none",
        "cost_reserve_bps": 0.0, "settlement": "immediate", "cost_profile": "per_share(0.001)",
        "slippage_bps": 5.0, "cost_sensitivity": [], "withholding": 0.0, "rights": "lapse",
        "unsupported": "fail", "bonus_shares_tradable": "at_ex",
        "delisting_policy": "last_price", "price_grid": "off",
        "money_rounding_rules": "half_up", "min_trade_value": 0, "min_trade_weight": 0.0,
        "rebalance_band": None, "band_mode": "edge", "tiebreak": "id", "shorting": True,
        "max_gross": "none", "max_net": "none", "borrow_bps": 0, "collateral_ratio": "none",
        "short_rebate_bps": 0, "cash_rate_bps": 0, "scenarios": "off", "short_bans": "off",
        "tif": "gtc", "exits": "none",
    }  # fmt: skip
    assert {k: got.sim[k] for k in expected} == expected
    assert got.fields["config"]["execution.at"] == {"value": "close", "place": "preset"}
    assert got.fields["config"]["delisting.scenarios"] == {"value": False, "place": "preset"}
    assert got.fields["scenarios"] == {"run": False, "value": "off", "place": "preset"}
    # True, which cannot be told from none written, and False ask for no name (Decision 8).
    for asked in (True, False):
        ran = nx.backtest(strategy, scenarios=asked, preset="zipline", snapshot=str(root),
                          start="2020-01-06", end="2020-01-10")  # fmt: skip
        assert ran.manifest is not None
        assert ran.manifest["scenarios"] == {"run": False, "value": "off", "place": "preset"}


def test_last_price_is_the_presets_alone(tmp_path: Path) -> None:
    # #924 Decisions, 2: no place a person writes takes it, and the preset records it.
    for run in ([], [(Place.CLI, {"delisting": {"policy": "last_price"}})]):
        text = "" if run else '[delisting]\npolicy = "last_price"\n'
        with pytest.raises(ConfigError) as refused:
            settings(tmp_path, text, *run)
        parts = refused.value.parts
        what = "[delisting] policy = 'last_price': not allowed"
        assert (refused.value.code, parts["what"]) == ("E16", what)
        assert parts["fix"] == "use one of 'observed_then_policy', 'observed_only', 'lo', 'hi'"
    config = settings(tmp_path, "", NAMED)
    assert config.values["delisting"]["policy"] == "last_price"
    assert config.given["delisting.policy"][-1][0] is Place.PRESET


def test_forbidden_in_toml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"\[defaults\] preset = 'zipline'"):
        settings(tmp_path, '[defaults]\npreset = "zipline"\n')


def test_preset_takes_the_height_of_its_place(tmp_path: Path) -> None:
    strategy = {"portfolio": {"tiebreak": "hash"}}
    (path := tmp_path / "nexusbt.toml").write_text(FILE, encoding="utf-8")
    config = _load_layers(path, strategy=strategy, run=[NAMED], markets=("KR",))
    # Named for the run, it wins over the strategy and the file, and says so.
    assert config.values["execution"]["at"] == "close"
    assert replaced(config) == {
        "execution.at": ("close", "preset", [("open", "nexusbt.toml")]),
        # its row gives no value: the default stands over the file's
        "execution.max_bar_participation": (0.10, "preset", [(0.2, "nexusbt.toml")]),
        "portfolio.tiebreak": ("id", "preset", [("hash", "strategy"), ("hash", "nexusbt.toml")]),
        "dividends.withholding": ({"KR": 0.0}, "preset", [({"KR": 0.154}, "nexusbt.toml")]),
    }  # fmt: skip
    # A table that names some markets at the preset's value replaced nothing.
    some = "[dividends]\nwithholding = {KR = 0.0}\n[shorting]\nborrow_bps = {KR = 0}\n"
    (path := tmp_path / "some.toml").write_text(some, encoding="utf-8")
    assert replaced(_load_layers(path, run=[NAMED], markets=("KR", "US"))) == {}
    # A dated cash rate gives way to the preset's rate of 0.
    dated = settings(tmp_path, '[account]\ncash_rate = {KRW = "KR_CALL"}\n', NAMED)
    assert dated.values["account"]["cash_rate"] is None
    # `realistic` in the file chooses no value (#919 Decision 8).
    named = settings(tmp_path, '[defaults]\npreset = "realistic"\n' + FILE)
    assert (named.values["execution"]["at"], replaced(named)) == ("open", {})


def test_explicit_value_beside_realistic_wins_and_is_reported(tmp_path: Path) -> None:
    asked = (Place.CLI, {"defaults": {"preset": "realistic"}, "execution": {"at": "close"}})
    config = settings(tmp_path, '[execution]\nat = "open"\n', asked)
    assert config.values["execution"]["at"] == "close"
    assert replaced(config) == {"execution.at": ("close", "CLI", [("open", "nexusbt.toml")])}


#: A value for each key the preset fixes, the preset's own among them.
BESIDE: dict[str, Any] = {
    "execution.order": "market", "execution.at": "close", "execution.limit_fill": "touch",
    "execution.max_order_age_sessions": 5, "execution.max_participation": 0.1,
    "execution.max_bar_participation": 0.2, "execution.volume_cap": "prior",
    "execution.max_open_auction_participation": 0.2,
    "execution.unknown_tradability": "assume_tradable",
    "execution.cost_reserve_bps": 0.0, "execution.min_trade_value": 0,
    "execution.min_trade_weight": 0.0, "execution.rebalance_band": 0.1,
    "execution.band_mode": "edge", "settlement.model": "immediate", "costs.profile": "none",
    "costs.statutory": True, "costs.sensitivity": [0, 1], "delisting.scenarios": False,
    "delisting.policy": "observed_only", "dividends.withholding": {"KR": 0.0},
    "corporate_actions.rights": "lapse", "corporate_actions.unsupported": "fail",
    "corporate_actions.bonus_shares_tradable": "at_ex", "portfolio.tiebreak": "id",
    "shorting.enabled": False, "shorting.max_gross": 1.0, "shorting.max_net": [-1.0, 1.0],
    "shorting.borrow_bps": {"KR": 0}, "shorting.collateral_ratio": {"KR": 0.5},
    "shorting.short_rebate_bps": {"KR": 0}, "account.cash_rate_bps": 0, "rounding.KR": {},
    "account.cash_rate": {"KRW": "KR_CALL"},
}  # fmt: skip


def test_value_zipline_fixes_given_beside_it_E16(  # noqa: N802 - plan's name
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert set(BESIDE) == {*ZIPLINE_KEYS, "rounding.KR"}  # each fixed key is tried
    for key, value in BESIDE.items():
        table, name = key.split(".")
        for place in (Place.CLI, Place.BACKTEST):  # the preset's height, either way round
            with pytest.raises(ConfigError) as refused:
                settings(tmp_path, "", NAMED, (place, {table: {name: value}}))
            assert f"preset='zipline' fixes {key} ({place})" in str(refused.value)
            assert f"leave {key} out" in str(refused.value)
    # A list of scenario names, which has an argument and no key (Decision 8).
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(2))  # fmt: skip
    with pytest.raises(ConfigError, match=r"leave scenarios out"):
        nx.backtest(strategy, preset="zipline", scenarios=["cost2x"])
    by_set = ["--set", "defaults.preset=zipline"]  # `--preset realistic` chooses none beside it
    for named in (["--preset", "zipline"], by_set, ["--preset", "realistic", *by_set]):
        assert main(["backtest", "s.py", *named, "--scenarios", "cost2x"]) == 1
        assert "leave --scenarios out" in capsys.readouterr().err
    with pytest.raises(NotImplementedError, match="--scenarios: not built"):  # without it
        main(["backtest", "s.py", "--scenarios", "cost2x", "--set", "oops"])
    # A key the preset does not fix is taken beside it.
    other = settings(tmp_path, "", NAMED, (Place.CLI, {"execution": {"adv_window": 30}}))
    assert other.values["execution"]["adv_window"] == 30


def test_a_preset_run_from_the_command_line_says_what_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    root = make_snapshot(tmp_path / "data", preset="tiny", markets=("KR",))
    (tmp_path / "strat.py").write_text(
        "import nexusbt as nx\nstrategy = nx.Strategy(universe=nx.universe('KR'),"
        " signal=nx.Price.close.latest,\n    rebalance=nx.daily(), portfolio=nx.top(2))\n",
        encoding="utf-8")  # fmt: skip
    asked = ["backtest", "strat.py", "--preset", "zipline", "--full", "--set",
             f"data.path={root}", "--start", "2020-01-06", "--end", "2020-03-31"]  # fmt: skip
    # in a process of its own, as the command is: `rerun` below then finds its modules
    script = f"import sys\nfrom nexusbt.cli.main import main\nsys.exit(main({asked!r}))\n"
    (tmp_path / "go.py").write_text(script, encoding="utf-8")
    made = subprocess.run([sys.executable, "go.py"], capture_output=True, text=True, check=True)
    assert "Traceback" not in made.stderr
    shown = made.stdout
    lines, run_id = shown.splitlines(), shown.split()[-1]
    assert lines[2] == "parity preset (not a realistic model)"  # 5.6.15's report header
    costs = next(line for line in lines if line.startswith("costs "))
    said = "slippage 5 bp · commission per_share(0.001) · no statutory charges included"
    assert costs.startswith(f"costs     {said} · turnover ")  # #1085 Decision 15
    assert f"· costs {said} · markets " in shown  # the details' `execution` line (--full)
    for untrue in ("no costs", "longs fully cash-funded"):
        assert untrue not in shown
    assert "assumed   market at next close · " in shown
    assumed = next(line for line in lines if line.startswith("assumptions "))
    assert assumed.endswith(" · cash may go below 0 (parity preset)")
    # The preset's same-bar cap acts: 5.6.6's session form, not `no fill cap` (#1171
    # Decisions, 1).
    capped = "fill qty capped by realized session volume (ex-post)"
    assert next(x for x in lines if x.startswith("assumed ")).endswith(f" · {capped}")
    assert f" · {capped} · " in assumed
    assert "no fill cap" not in shown
    folder = tmp_path / "runs" / run_id
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["policies"]["fill_model"] == "zipline-close-v1"
    assert "cash may go below 0 (parity preset)" in manifest["assumptions"]
    assert "no costs and no statutory charges included" not in manifest["assumptions"]
    rows = pq.read_table(folder / "orders.parquet").to_pylist()
    fills = [r for r in rows if r["event_kind"] == "fill"]
    assert {r["fill_rule"] for r in fills} == {"zipline_close"}
    for r in fills:  # the close of a session after the decision's
        assert r["session_date"].strftime("%Y%m%d") > r["decision_id"].split(":")[1]
    for r in fills:  # PerShare(0.001, min 0) in won, a minor unit of 0, rounded half up
        assert r["commission_minor"] == int(r["fill_qty"] * 0.001 + 0.5)
        assert r["bps_cost_minor"] == r["tax_minor"] == r["other_cost_minor"] == 0
    events = pq.read_table(folder / "account_events.parquet").to_pylist()
    paid = {r["event_id"]: r["commission_minor"] for r in fills if r["commission_minor"]}
    assert {e["event_chain_id"]: -e["amount_minor"] for e in events if e["kind"] == "cost"} == paid
    below = [e for e in events if e["kind"] == "fill_cash" and e["cash_after_minor"] < 0]
    assert below  # all the capital is targeted and 5 bp comes on top
    assert not any(e["shortfall"] for e in events)  # a fill is no obligation (5.9.1)
    assert main(["rerun", run_id]) == 0
    assert "outputs identical" in capsys.readouterr().out


def test_the_presets_later_knobs_pass_only_with_the_whole_preset() -> None:
    for alone in ({"fill_model": "zipline-close-v1"}, {"shorting": True},
                  {"cost_profile": "per_share(0.001)"}):  # fmt: skip
        with pytest.raises(CapabilityError, match=next(iter(alone))):
            refuse_unapplied(replace(SimConfig(), **alone))
    # the preset's own knobs and the close fill are not the whole of it
    own: dict[str, Any] = dict(ZIPLINE_ONLY)
    with pytest.raises(CapabilityError, match="fill_model"):
        refuse_unapplied(replace(SimConfig(at=ExecutionAtPolicy.CLOSE), **own))


def test_an_unknown_rounding_is_refused() -> None:
    with pytest.raises(ValueError, match="sizing_rounding is 'nearest'"):
        SimConfig(sizing_rounding="nearest")


def test_an_unknown_capacity_basis_is_refused() -> None:
    # Appendix C's two; any other value would run with no cap at all (#1171).
    for unknown in ("none", "lagged-adv"):
        with pytest.raises(ValueError, match=f"capacity_basis is '{unknown}': use 'lagged_adv'"):
            SimConfig(capacity_basis=unknown)
