"""Spec 4.5 F-13 and 5.6.13 on a synthetic package without `delistings`
(`degrade=["no_delistings"]`): an instrument that left gets an `unobserved` row built in memory,
and a holding into its exit takes 5.6.13's policy value, or E13 under the default."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import shutil
import warnings
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._journal import KINDS
from nexusbt.contracts import (
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    DecimalRatioPolicy,
    DelistingPolicy,
    ResolvedActions,
    SessionInputs,
    TargetFrame,
)
from nexusbt.data import CapabilityRequest, DataConfig, Snapshot, open_snapshot
from nexusbt.data._capabilities import said as said_of
from nexusbt.data._f13 import exit_day
from nexusbt.data._view import _built_exits, market_view
from nexusbt.execution import SimConfig, StepResult, simulate, step_session
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.actions import resolve
from nexusbt_tds.hash import write_hashes

pytestmark = pytest.mark.unit
NAME = "KR:T00006"  # the one KR name of this package that leaves: delisted on 2015-11-18


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_snapshot(tmp_path_factory.mktemp("f13") / "snap", preset="small", n_kr=6,
                         n_us=6, degrade=["no_delistings"])  # fmt: skip


def opened(root: Path) -> Snapshot:
    with warnings.catch_warnings():  # F-13's E30, which the first test reads
        warnings.simplefilter("ignore")
        return open_snapshot(DataConfig(path=root),
                             required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip


@pytest.fixture(scope="module")
def no_delisted_on(package: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`package` with NAME's `delisted_on` null: only its `last_session`, 2015-11-16, before
    the KR watermark, says that it left."""
    root = shutil.copytree(package, tmp_path_factory.mktemp("last") / "snap")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    (entry,) = [d for d in data["datasets"] if d["name"] == "instruments"]
    for f in entry["files"]:
        rows = (table := pq.read_table(part := root / f["path"])).to_pylist()
        for r in rows:
            if r["instrument_id"] == NAME:
                r["delisted_on"] = None
        pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), part)
        f.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def no_targets() -> TargetFrame:
    text = pa.string()
    schema = pa.schema([("decision_id", text), ("session_date", pa.date32()),
                        ("instrument_id", text), ("final_weight", pa.float64())])  # fmt: skip
    coverage = pa.table({"decision_id": pa.array([], pa.string()),
                         "n_tied_at_cutoff": pa.array([], pa.int32())})  # fmt: skip
    return TargetFrame(pa.Table.from_pylist([], schema=schema), coverage)


def test_F13_unobserved_synthesized(package: Path) -> None:  # noqa: N802 - plan T3.11's name
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        snapshot = open_snapshot(DataConfig(path=package),
                                 required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip
    # The fallback is used, counted per market and said once (E30, 4.4-5).
    assert [(f.id, f.dataset, f.market, f.count) for f in snapshot.fallbacks] == [
        ("F-13", "delistings", "KR", 1), ("F-13", "delistings", "US", 3)]  # fmt: skip
    assert [str(w.message).splitlines()[0] for w in said] == ["DataProfileWarning [E30] F-13"]
    sentence = ("fallback F-13 used: an exit with no delistings row read as unobserved, with the"
                " engine's assumed range (markets KR, US)")  # the owner's, 2026-12-07  # fmt: skip
    assert f"  what   {sentence}" in str(said[0].message).splitlines()
    assert sentence in snapshot._recorded()["assumptions"]
    one = [f for f in snapshot.fallbacks if f.market == "KR"]
    assert said_of(one) == [sentence.replace("(markets KR, US)", "(market KR)")]
    view = market_view(snapshot, "KR", dt.date(2015, 11, 2), dt.date(2015, 11, 30))
    (row,) = view.delistings
    k = view.instruments.index(NAME)
    last = int(np.flatnonzero(np.isfinite(view.close_price[:, k]))[-1])
    assert row == {
        "delisting_id": f"F-13:{NAME}", "instrument_id": NAME,
        "exit_date": dt.date(2015, 11, 18), "last_trading_date": dt.date(2015, 11, 16),
        "ref_date": dt.date(2015, 11, 16), "ref_price": float(view.close_price[last, k]),
        "exit_value_status": "unobserved", "ret_observed": None,
        "ret_observed_includes_distributions": None, "ret_policy": None, "ret_lo": None,
        "ret_hi": None, "policy_id": None, "pay_date": None, "handled_by_event_id": None,
        "ts_value_available": None, "ts_exit_known": None, "fallback": "F-13"}  # fmt: skip
    assert view.calendar[view.first + last] == dt.date(2015, 11, 16)
    # 10 shares held into its exit. The default reads `ret_policy`, null: E13, its fix the
    # policies, and no producer's name (#1084's criterion).
    shares = np.zeros(len(view.instruments), np.int64)
    shares[k] = 10
    start = dataclasses.replace(AccountState.start(len(shares), 0), qty=shares,
                                sellable_qty=shares)  # fmt: skip
    with pytest.raises(AccountingDataError) as stopped:
        simulate(no_targets(), view, SimConfig(), start, None)
    text = str(stopped.value)
    assert text.splitlines()[2:6] == [
        f"  what   delisting F-13:{NAME}: ret_policy is null under [delisting] policy ="
        " 'observed_then_policy'",
        f"  where  no delistings row for {NAME}: fallback F-13 built it from instruments",
        "  why    the terminal value of a held delisting cannot be computed without it"
        " (5.6.13)",
        "  fix    set [delisting] policy = 'observed_only', 'lo' or 'hi', or add a delistings"
        f" row for {NAME} to the package"]  # fmt: skip
    assert "nexusbt-synth" not in text
    assert "producer" not in text
    # `lo` and `hi` take the range the engine assumes on the capital left after the
    # liquidating distribution ex on 11-17, which is a receivable of its own (5.6.13 (c)):
    # -1 loses that capital, 0 keeps it, so `hi` and the distribution make 10 x `ref_price`.
    x = view.calendar.index(dt.date(2015, 11, 18)) - view.first
    for policy in ("lo", "hi"):
        config = SimConfig(delisting_policy=DelistingPolicy(policy))
        state = simulate(no_targets(), view, config, start, None).steps[x].state
        owed = state.receivable_amount_minor.tolist()
        assert (int(state.qty[k]), len(owed)) == (0, 1)  # the distribution's, paid later
        total = {"lo": owed[0], "hi": round(10 * row["ref_price"])}[policy]
        assert (state.cash_minor + owed[0], policy) == (total, policy)


D = dt.date
SESSIONS = [D(2020, 1, 2), D(2020, 1, 3), D(2020, 1, 6)]


@pytest.mark.parametrize(("row", "watermark", "exit_date"), [
    ({"delisted_on": D(2020, 1, 3), "last_session": D(2020, 1, 2)}, D(2020, 1, 6), D(2020, 1, 3)),
    ({"delisted_on": None, "last_session": D(2020, 1, 3)}, D(2020, 1, 6), D(2020, 1, 6)),
    # no session after it in the calendar: that session itself (TDS 5.13, #747)
    ({"delisted_on": None, "last_session": D(2020, 1, 6)}, D(2020, 1, 7), D(2020, 1, 6)),
    ({"delisted_on": None, "last_session": D(2020, 1, 6)}, D(2020, 1, 6), None),  # not before
    ({"delisted_on": None, "last_session": D(2020, 1, 3)}, None, None),  # no watermark
    ({"delisted_on": None, "last_session": None}, D(2020, 1, 6), None),
])  # fmt: skip
def test_exit_date_of_an_instrument(row: dict[str, D | None], watermark: D | None,
                                    exit_date: D | None) -> None:  # fmt: skip
    assert exit_day(row, SESSIONS, watermark) == exit_date


def test_F13_of_a_last_session_alone(no_delisted_on: Path) -> None:  # noqa: N802 - plan T3.11's
    snapshot = opened(no_delisted_on)
    assert [(f.market, f.count) for f in snapshot.fallbacks] == [("KR", 1), ("US", 3)]
    view = market_view(snapshot, "KR", dt.date(2015, 11, 2), dt.date(2015, 11, 30))
    (row,) = view.delistings
    # the session after its last, 2015-11-16, a Monday
    assert (row["delisting_id"], row["exit_date"], row["ref_date"]) == (
        f"F-13:{NAME}", dt.date(2015, 11, 17), dt.date(2015, 11, 16))  # fmt: skip


def test_F13_takes_the_close_before_a_view_with_none(package: Path) -> None:  # noqa: N802
    snapshot = opened(package)
    early = market_view(snapshot, "KR", dt.date(2015, 11, 2), dt.date(2015, 11, 30))
    # the view starts after NAME's last valid close, 2015-11-16: no close of its own in it
    late = market_view(snapshot, "KR", dt.date(2015, 11, 17), dt.date(2015, 11, 30))
    k = late.instruments.index(NAME)
    assert not np.isfinite(late.close_price[late.first :, k]).any()
    assert late.delistings == early.delistings
    assert (late.delistings[0]["ref_date"], late.delistings[0]["ref_price"]) == (
        dt.date(2015, 11, 16), early.delistings[0]["ref_price"])  # fmt: skip


def test_F13_with_no_instruments_or_no_close() -> None:  # noqa: N802 - plan T3.11's
    block = SimpleNamespace(instrument_ids=("X",), dates=np.array(["2020-01-03"], "datetime64[D]"),
                            values={"close": np.array([[np.nan]])})  # fmt: skip
    nothing, at = np.array([np.nan]), np.array([-1])
    assert _built_exits(None, (), SESSIONS, "2020-01-06", block, nothing, at) == ()
    left = pa.table({"instrument_id": ["X"], "delisted_on": [D(2020, 1, 6)],
                     "last_session": [D(2020, 1, 3)]})  # fmt: skip
    (row,) = _built_exits(left, (), SESSIONS, "2020-01-06", block, nothing, at)
    assert (row["ref_date"], np.isnan(row["ref_price"])) == (None, True)  # no close anywhere
    (row,) = _built_exits(left, (), SESSIONS, "2020-01-06", block, np.array([5.0]), np.array([0]))
    assert (row["ref_date"], row["ref_price"]) == (D(2020, 1, 2), 5.0)  # the close before


MONDAY = dt.datetime(2024, 4, 1, tzinfo=dt.UTC)


def merge(
    qty: int,
    prev: tuple[float, float] = (900.0, 3_000.0),
    config: SimConfig | None = None,
    late: bool = False,
    b: int = 0,
    cash: int = 0,
    held_then: int | None = None,
    before_run: bool = False,
    **terms: Any,
) -> StepResult:
    """Monday's start with `qty` shares of A, `b` of B and `cash`, A's stock merger into B,
    1 new share for 3 old, taking effect then (first known an hour after, with `late`, and
    read on Tuesday); `terms` the event row's other cells."""
    known = MONDAY + dt.timedelta(hours=1) if late else MONDAY - dt.timedelta(days=30)
    row = {"event_id": "M", "instrument_id": "A", "kind": "stock_merger", "status": "effective",
           "ts_effective": MONDAY, "ts_announced": known, "ts_terms_available": known,
           "revision_of": None, "new_instrument_id": "B", "ratio_num": 1, "ratio_den": 3,
           "ratio_new_per_old": 1 / 3} | terms  # fmt: skip
    table = pa.Table.from_pylist([row])
    day = 2 if late else 1
    opens = (MONDAY - dt.timedelta(days=3), MONDAY, MONDAY + dt.timedelta(days=1))

    def at(n: int) -> ActionsAt:
        return ActionsAt(opens[n], ResolvedActions(resolve(table, opens[n]).chains))

    shares = np.array([qty, b])
    state = dataclasses.replace(AccountState.start(2, cash), qty=shares,
                                sellable_qty=np.maximum(shares, 0),
                                avg_cost=np.array([800.0, 3_000.0 if b else np.nan]))  # fmt: skip
    bar = np.array([1_000.0, 3_000.0])
    # late: Friday's and Monday's starts (none with `held_then` -1), and Friday's prices,
    # 950 and 2,800; `before_run`, a run from Tuesday, Friday's close the one before it
    then = np.array([qty if held_then is None else held_then, b])
    starts = ((0, opens[0], then), (1, opens[1], then)) if late and held_then != -1 else ()
    friday = np.array([950.0, 2_800.0])
    past: tuple[Any, ...] = ((0, friday, friday),) if late else ()
    last = None
    if before_run:
        starts, past = ((1, opens[1], then), (2, opens[2], then)), ()
        epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
        last = (friday, np.full(2, (opens[0] - epoch) // dt.timedelta(microseconds=1)))
    inputs = SessionInputs(day, bar, bar, bar, np.ones(2, np.int64), 0, actions=at(day),
                           before=at(day - 1), instruments=("A", "B"), prev_mark=np.array(prev),
                           calendar=tuple(d.date() for d in opens), currency="KRW",
                           held_at_starts=starts, past_prices=past,
                           last_close=None if last is None else last[0],
                           last_close_open_us=None if last is None else last[1])  # fmt: skip
    return step_session(state, inputs, config or SimConfig())


def test_merger_exact_ratio() -> None:
    # 5.6.1 (1): 300 shares by 1/3 are 100 of B and no cash. Under `literal` with no exact
    # ratio, the f64 column is what is read: 0.3333 makes 99 and 0.99 of a share.
    exact = merge(300).state
    assert (exact.qty.tolist(), exact.cash_minor) == ([0, 100], 0)
    literal = SimConfig(decimal_ratio=DecimalRatioPolicy.LITERAL)
    read = merge(300, config=literal, ratio_num=None, ratio_den=None,
                 ratio_new_per_old=0.3333).state  # fmt: skip
    assert read.qty.tolist() == [0, 99]
    assert read.cash_minor == round(Fraction(0.3333 * 300 - 99) * 3_000)  # 0.99 of a share


def journal(state: AccountState) -> list[tuple[str, int, int, int]]:
    """The journal's rows: kind, instrument, quantity change and amount."""
    return list(zip([KINDS[k] for k in state.journal_kind.tolist()],
                    state.journal_instrument_idx.tolist(), state.journal_qty_delta.tolist(),
                    state.journal_amount_minor.tolist(), strict=True))  # fmt: skip


def test_mixed_merger_cash_and_shares() -> None:
    # 5.6.12 (#1084 Decisions, 14): 301 shares of A, 1 of B and 500 won for each share of A:
    # the 150,500 won a `terminal_entitlement` carrying the 301 shares that leave, paid at
    # this session's (c) with no later pay date; 100 of B; 1/3 of B at 3,000, 1,000 won.
    s = merge(301, kind="mixed_merger", cash_per_share=500.0).state
    assert (s.qty.tolist(), s.sellable_qty.tolist(), s.cash_minor) == ([0, 100], [0, 100],
                                                                       151_500)  # fmt: skip
    assert journal(s)[:3] == [
        ("terminal_entitlement", 0, -301, 150_500),
        ("share_change", 1, 100, 0),
        ("cash_in_lieu", 1, 0, 1_000),
    ]
    assert s.avg_cost[1] * 100 == pytest.approx(301 * 800.0)  # the holding's whole cost


def test_short_stock_merger() -> None:
    # 5.6.12: a short holding becomes the new name's short, `sign(q) x ((|q| x num) div den)`,
    # none of it sellable; the short pays its fraction, 1/3 of 3,000.
    s = merge(-301, cash=10_000).state
    assert (s.qty.tolist(), s.sellable_qty.tolist(), s.cash_minor) == ([0, -100], [0, 0],
                                                                       9_000)  # fmt: skip
    assert journal(s) == [("share_change", 0, 301, 0), ("share_change", 1, -100, 0),
                          ("cash_in_lieu", 1, 0, -1_000)]  # fmt: skip
    assert s.avg_cost[1] == pytest.approx(301 * 800.0 / 100)


def test_merger_first_known_late() -> None:
    # 5.3.3a (10), #1084 Decisions, 12: first known on Monday after its start and read on
    # Tuesday, the holding at Monday's start is converted, 301 shares into 100 of B, and the
    # 1/3 of a share is paid at Friday's valuation price of B, 2,800: 933.33, 933 won.
    s = merge(301, late=True).state
    assert (s.qty.tolist(), s.cash_minor) == ([0, 100], 933)
    # A mixed one too: its 500 won a share, 150,500, and the fraction.
    mixed = merge(301, late=True, kind="mixed_merger", cash_per_share=500.0).state
    assert (mixed.qty.tolist(), mixed.cash_minor) == ([0, 100], 151_433)
    # Without the holding at Monday's start, the loop cannot book it (E18).
    # Effective before a run from Tuesday: the run's first holding, priced at the close
    # before the run (#1084 Decisions, 16).
    before = merge(301, late=True, before_run=True).state
    assert (before.qty.tolist(), before.cash_minor) == ([0, 100], 933)
    # The loop's `Feed` gives every start; a caller that gives none breaks its contract.
    with pytest.raises(AssertionError, match="no holding of its effective start"):
        merge(301, late=True, held_then=-1)


def test_merger_stops() -> None:
    # 5.6.12: a new instrument that is not one of the market's is E13, as is a fraction with
    # no previous close of either name to be paid at.
    with pytest.raises(AccountingDataError) as missing:
        merge(301, new_instrument_id="C")
    assert str(missing.value).splitlines()[1:7] == [
        "  layer  data — corporate_actions / column new_instrument_id",
        "  what   stock_merger M of A: new instrument C is not an instrument of this market",
        "  where  table corporate_actions, key event_id=M, column new_instrument_id",
        "  why    a held merger's holding becomes the new instrument's shares, which the engine"
        " does not invent (5.6.12)",
        "  fix    ask the producer for the new instrument's row in instruments, in this market",
        "  more   spec 5.6.12; 6.6 E13"]  # fmt: skip
    with pytest.raises(AccountingDataError, match="no previous close of A or B to pay"):
        merge(301, prev=(math.nan, math.nan))
    # Into a name held the other way: a long and a short of one name would be one (E18).
    with pytest.raises(CapabilityError) as into:
        merge(300, b=-10)
    assert str(into.value).splitlines()[2:7:4] == [
        "  what   a held stock_merger into B, held short, is not built yet",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    with pytest.raises(CapabilityError, match="a held stock_merger into B, held long,"):
        merge(-300, b=10)
    # A short's fraction paid beyond the cash: 5.6.7 does not name it a mandatory obligation.
    with pytest.raises(CapabilityError) as beyond:
        merge(-301)
    assert str(beyond.value).splitlines()[2:7:4] == [
        "  what   a held stock_merger of a short holding whose fraction's cash is more than the"
        " cash, is not built yet",
        "  more   spec 5.6.7 and 6.6 E18"]  # fmt: skip
    # A mixed merger's cash owed by a short: an obligation at an exit, not booked yet.
    with pytest.raises(CapabilityError) as owed:
        merge(-300, cash=10_000, kind="mixed_merger", cash_per_share=500.0)
    assert str(owed.value).splitlines()[2:7:2] == [
        "  what   a held mixed_merger of a short holding is not built yet",
        "  why    a short owes the merger's cash per share, an obligation at an exit the"
        " engine does not book yet",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    # A mixed merger with no cash per share: E13, as a cash merger's (5.6.1).
    with pytest.raises(AccountingDataError) as null:
        merge(300, kind="mixed_merger", cash_per_share=None)
    assert str(null.value).splitlines()[2:5:2] == [
        "  what   mixed_merger M of A: cash_per_share is null on a held name",
        "  why    a held mixed merger's cash is q x cash_per_share, and the engine assumes no"
        " amount for it (5.6.1, 5.6.12)"]  # fmt: skip
    # Into a name held long: its shares and cost are added to.
    added = merge(300, b=10).state
    assert added.qty.tolist() == [0, 110]
    assert added.avg_cost[1] * 110 == pytest.approx(300 * 800.0 + 10 * 3_000.0)
    # First known late, the name traded since: the shares traded have no new shares (E18).
    with pytest.raises(CapabilityError) as late:
        merge(300, late=True, held_then=200)
    assert str(late.value).splitlines()[2:7] == [
        "  what   a held stock_merger read after its effective session, traded since, is not"
        " built yet",
        "  where  corporate_actions, on stock_merger M of A, read at the session of 2024-04-02",
        "  why    5.3.3a (10) books the holding at its start, and the shares traded since have no"
        " new shares to take",
        "  fix    end the run before 2024-04-02",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    # Under `exclude_instrument`, no exact ratio: 5.6.1's removal is T3.9b's.
    with pytest.raises(CapabilityError, match="without an exact ratio"):
        merge(300, ratio_num=None, ratio_den=None)
