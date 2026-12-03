"""Spec 5.6.2, INV-18: the order table's statuses and its four quantities (T3.4, #911).
Expected quantities are written by hand; the transition list and the reason names are read
from the spec's own text."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

import nexusbt.accounting as acct
from nexusbt.accounting import AccountState
from nexusbt.execution import _orders as o
from nexusbt.execution import _sizing as z
from nexusbt.execution._orders import OrderType, Purpose, Side, Status

pytestmark = pytest.mark.unit
SPEC = (Path(__file__).parents[3] / "docs/spec/engine-spec-v3.4.md").read_text(encoding="utf-8")


def table(*orders: tuple[Side, int], status: Status = Status.ACCEPTED) -> AccountState:
    """One instrument and an order per (side, requested quantity), each at `status`."""
    state = AccountState.start(1, 0)
    for side, qty in orders:
        state = o.add(state, instrument_idx=0, side=side, requested_qty=qty, decision_price=1e4,
                      eligible_from_session=1)  # fmt: skip
    return replace(state, order_status=np.full(len(orders), status, np.int8))


def quantities(state: AccountState, row: int = 0) -> tuple[int, ...]:
    """requested / filled / cancelled / remaining."""
    return tuple(int(getattr(state, f"order_{k}_qty")[row])
                 for k in ("requested", "filled", "cancelled", "remaining"))  # fmt: skip


def test_allowed_transitions_only() -> None:
    listed = re.search(r"Allowed transitions: (.+?)\. PARTIALLY_FILLED of", SPEC)
    assert listed is not None
    allowed = {(a, b) for part in listed[1].split(", ")
               for a, to in [part.split("→")] for b in to.split("|")}  # fmt: skip
    assert len(allowed) == 16  # 3 from NEW, 5 from ACCEPTED, 4 each from the other two
    assert [s.name for s in Status] == ["NEW", "ACCEPTED", "TRIGGERED", "PARTIALLY_FILLED",
                                        "FILLED", "CANCELLED", "EXPIRED", "REJECTED"]  # fmt: skip
    table_pairs = {(a.name, b.name) for a, to in o.TRANSITIONS.items() for b in to}
    assert table_pairs == allowed
    # Each function that enters a status does so only along that list, from every status.
    enter: dict[Status, Callable[[AccountState], tuple[AccountState, o.OrderEvent]]]
    enter = {Status.ACCEPTED: lambda s: o.move(s, 0, Status.ACCEPTED),
             Status.TRIGGERED: lambda s: o.move(s, 0, Status.TRIGGERED),
             Status.PARTIALLY_FILLED: lambda s: o.fill(s, 0, 200),
             Status.FILLED: lambda s: o.fill(s, 0, 500),
             Status.CANCELLED: lambda s: o.cancel(s, 0, "replaced")}  # fmt: skip
    for was in Status:
        for to, call in enter.items():
            state = table((Side.BUY, 500), status=was)
            if (was.name, to.name) in allowed:
                assert Status(call(state)[0].order_status[0]) is to
            else:
                with pytest.raises(AssertionError, match=r"is not a transition|is an end status"):
                    call(state)
    # A status that says something about the quantities is not entered without them, an
    # ended order takes no quantity event, and a trigger is kept.
    for to in (Status.PARTIALLY_FILLED, Status.FILLED, Status.CANCELLED, Status.EXPIRED,
               Status.REJECTED):  # fmt: skip
        with pytest.raises(AssertionError, match=f"{to.name} is not entered without"):
            o.move(table((Side.BUY, 500)), 0, to)
    ended = o.cancel(table((Side.BUY, 500)), 0, "replaced")[0]
    with pytest.raises(AssertionError, match="CANCELLED is an end status"):
        o.qty_cancelled(ended, 0, 1, "insufficient_cash")
    stop = o.fill(o.move(table((Side.BUY, 500)), 0, Status.TRIGGERED)[0], 0, 200)[0]
    assert (int(stop.order_status[0]), int(stop.order_trigger_state[0])) == (
        Status.PARTIALLY_FILLED, o.TriggerState.TRIGGERED)  # fmt: skip
    names = set(re.findall(r"^\| `(\w+)` \| (?:`|a |an |the )", SPEC, re.M))
    assert names >= o.REASONS
    assert len(o.REASONS) == 41


def test_quantity_conservation() -> None:
    # An order a new decision replaces keeps nothing remaining (#911 Decisions).
    state, event = o.cancel(table((Side.BUY, 500)), 0, "replaced")
    assert quantities(state) == (500, 0, 500, 0)
    assert (event.kind, event.reason, event.status) == ("CANCELLED", "replaced", Status.CANCELLED)
    state, _ = o.fill(table((Side.BUY, 500)), 0, 200)
    assert quantities(o.cancel(state, 0, "replaced")[0]) == (500, 200, 300, 0)
    # An order that expires or is rejected keeps nothing remaining either (#911 Decisions).
    expired, event = o.end(state, 0, Status.EXPIRED, "max_age")
    assert (quantities(expired), event.kind, event.qty) == ((500, 200, 300, 0), "EXPIRED", 300)
    rejected = o.end(table((Side.BUY, 500), status=Status.NEW), 0, Status.REJECTED, "lot_zero")[0]
    assert (quantities(rejected), rejected.order_status[0]) == ((500, 0, 500, 0), Status.REJECTED)
    with pytest.raises(AssertionError, match="order 0: FILLED is not ended this way"):
        o.end(state, 0, Status.FILLED, "replaced")
    leaving = replace(state, order_purpose=np.array([o.Purpose.EXIT], np.int8))
    with pytest.raises(AssertionError, match="order 0: EXPIRED is not ended this way"):
        o.end(leaving, 0, Status.EXPIRED, "max_age")  # an exit order does not expire
    # `add` takes an order's own cells: no status, and no quantity but the requested one.
    for cells in ({"status": Status.FILLED}, {"remaining_qty": 3}, {"requested_qty": -1}):
        asked = {"instrument_idx": 0, "side": Side.BUY, "requested_qty": 5, "decision_price": 1.0,
                 "eligible_from_session": 1} | cells  # fmt: skip
        with pytest.raises(AssertionError, match="an order is not added with"):
            o.add(state, **asked)
    with pytest.raises(AssertionError, match="an order is not added with"):
        o.add(state, side=Side.BUY, requested_qty=5)
    # Random quantity events on 50 orders: requested = filled + cancelled + remaining, always.
    rng = np.random.default_rng(911)
    state = table(*[(Side.BUY, int(q)) for q in rng.integers(1, 1_000, 50)])
    for _ in range(400):
        row = int(rng.integers(50))
        left = quantities(state, row)[3]
        if left == 0:
            continue
        qty = int(rng.integers(1, left + 1))
        if rng.random() < 0.5:
            state, _ = o.fill(state, row, qty)
        else:
            state, _ = o.qty_cancelled(state, row, qty, "insufficient_cash")
        for r in range(50):
            requested, filled, cancelled, remaining = quantities(state, r)
            assert requested == filled + cancelled + remaining
            assert min(filled, cancelled, remaining) >= 0
            ended = Status(state.order_status[r]) in (Status.FILLED, Status.CANCELLED)
            assert (remaining == 0) == ended
    assert int(state.qty[0]) == int(state.order_filled_qty.sum())
    # More than remains, or a table whose quantities do not add up, is an engine bug.
    with pytest.raises(AssertionError, match="INV-18"):
        o.fill(table((Side.BUY, 500)), 0, 501)
    broken = replace(table((Side.BUY, 500)), order_filled_qty=np.array([1]))
    with pytest.raises(AssertionError, match="INV-18"):
        o.qty_cancelled(broken, 0, 1, "insufficient_cash")
    with pytest.raises(AssertionError, match="order 0: a fill of 0"):
        o.fill(table((Side.BUY, 500)), 0, 0)
    with pytest.raises(AssertionError, match="'no_cash' is not a reason"):
        o.qty_cancelled(table((Side.BUY, 500)), 0, 1, "no_cash")


def test_partial_cancel_is_qty_event_not_status() -> None:
    # A buy of 500 short of cash for 100: the quantity leaves, the status stays.
    state, event = o.qty_cancelled(table((Side.BUY, 500)), 0, 100, "insufficient_cash")
    assert quantities(state) == (500, 0, 100, 400)
    assert Status(state.order_status[0]) is Status.ACCEPTED
    assert (event.kind, event.reason, event.qty) == ("qty_cancelled", "insufficient_cash", 100)
    state, event = o.fill(state, 0, 100)
    assert (quantities(state), event.status) == ((500, 100, 100, 300), Status.PARTIALLY_FILLED)
    # Only when nothing remains does it end: CANCELLED by the last reducing reason, since it
    # did not fill in full; an order that fills what was left of it is CANCELLED too.
    ended, event = o.qty_cancelled(state, 0, 300, "insufficient_cash")
    assert (quantities(ended), event.status) == ((500, 100, 400, 0), Status.CANCELLED)
    assert o.fill(state, 0, 300)[1].status is Status.CANCELLED
    assert o.fill(table((Side.BUY, 500)), 0, 500)[1].status is Status.FILLED
    # An order rebased to 0 shares has not filled (#911 Decisions).
    assert o.end_status(0, 0) is Status.CANCELLED
    assert o.end_status(9, 9) is Status.FILLED


def test_ten_buys_then_one_sell_leave_integer_zero() -> None:
    state = table(*[(Side.BUY, 7)] * 10, (Side.SELL, 70))
    for row in range(10):
        state, _ = o.fill(state, row, 7)
    assert (int(state.qty[0]), int(state.sellable_qty[0])) == (70, 70)
    state, event = o.fill(state, 10, 70)
    assert state.qty.dtype == np.int64
    assert (state.qty.tolist(), state.sellable_qty.tolist()) == ([0], [0])
    assert state.order_remaining_qty.tolist() == [0] * 11
    assert set(state.order_status.tolist()) == {Status.FILLED}
    assert event.status is Status.FILLED
    # A sell does not cross the holding's sign: one more share is an engine bug, not a short.
    more = table(*[(Side.BUY, 7)], (Side.SELL, 8))
    more, _ = o.fill(more, 0, 7)
    with pytest.raises(AssertionError, match="SELL 8 crosses the holding 7"):
        o.fill(more, 1, 8)
    # Nor does it take shares that are not sellable: 7 held, 5 of them sellable.
    locked = replace(table((Side.SELL, 7)), qty=np.array([7]), sellable_qty=np.array([5]))
    with pytest.raises(AssertionError, match=r"SELL 7 crosses the holding 7 \(sellable 5\)"):
        o.fill(locked, 0, 7)


def closes(x: float, y: float, day: int) -> tuple[acct.Marks, dt.datetime]:
    """The two instruments' raw closes of `day`, and the instant they became available."""
    at = dt.datetime(1970, 1, 1, tzinfo=dt.UTC) + dt.timedelta(days=day)
    seen = np.full(2, day * 86_400_000_000)
    return acct.Marks(np.arange(2, dtype=np.int32), np.array([x, y]), seen, 0), at


def test_frozen_shares_from_decision_value() -> None:
    # Cash 400,000 won and 60 shares of X at 10,000: V is 1,000,000 won, not the cash.
    state = replace(AccountState.start(2, 400_000), qty=np.array([60, 0]))
    marks, at = closes(10_000.0, 2_500.0, 1)
    v = acct.value(state, marks, acct.FxView(), asof=at).decision_value
    assert v == 1_000_000
    target = z.target_shares(np.array([0.5, 0.5]), v, marks.price, np.ones(2, np.int64), 0)
    assert target.tolist() == [50, 200]  # 500,000 won each (the cash alone would buy 80 of Y)
    state = z.place(state, target, marks.price, 2)
    assert state.order_side.tolist() == [Side.SELL, Side.BUY]
    assert state.order_requested_qty.tolist() == [10, 200]
    assert state.order_remaining_qty.tolist() == [10, 200]
    assert state.order_status.tolist() == [Status.NEW] * 2
    assert state.order_eligible_from_session.tolist() == [2, 2]
    # The next closes give another V and other targets; the waiting orders keep theirs.
    marks, at = closes(12_000.0, 2_000.0, 2)
    v = acct.value(state, marks, acct.FxView(), asof=at).decision_value
    assert v == 1_120_000
    again = z.target_shares(np.array([0.5, 0.5]), v, marks.price, np.ones(2, np.int64), 0)
    assert again.tolist() == [46, 280]
    assert state.order_requested_qty.tolist() == [10, 200]


def test_decision_price_recorded() -> None:
    # Long 10 of X to short 5, and a buy of 3 of Y: each order carries the raw close of the
    # decision row of its own instrument, both legs of the sign change included.
    state = replace(AccountState.start(2, 0), qty=np.array([10, 0]))
    state = z.place(state, np.array([-5, 3]), np.array([12.2, 50.0]), 7)
    assert state.order_side.tolist() == [Side.SELL, Side.SELL_SHORT, Side.BUY]
    assert state.order_requested_qty.tolist() == [10, 5, 3]
    assert state.order_instrument_idx.tolist() == [0, 0, 1]
    assert state.order_decision_price.tolist() == [12.2, 12.2, 50.0]


def told(events: list[o.OrderEvent]) -> list[tuple[str, str | None, int, str]]:
    return [(e.kind, e.reason, e.qty, e.status.name) for e in events]


def test_rebase_keeps_the_status_and_names_split_fraction() -> None:
    # #914 Decisions, 5 and 6: a buy of 10 and a 1-for-3 consolidation is 3 / 0 / 0 / 3, still
    # ACCEPTED, no reason; a buy of 100 in lots of 10 is 33 / 0 / 3 / 30, `split_fraction`.
    state, events = o.rebase(table((Side.BUY, 10)), 0, Fraction(1, 3), 1)
    assert (quantities(state), told(events)) == (
        (3, 0, 0, 3),
        [("order_rebased", None, 0, "ACCEPTED")],
    )
    state, events = o.rebase(table((Side.BUY, 100)), 0, Fraction(1, 3), 10)
    assert quantities(state) == (33, 0, 3, 30)
    assert told(events) == [("order_rebased", "split_fraction", 3, "ACCEPTED")]
    # It ends CANCELLED, not FILLED, when 30 of the 33 fill: the 3 the rebase took stay cancelled.
    state, event = o.fill(state, 0, 30)
    assert (quantities(state), event.status) == ((33, 30, 3, 0), Status.CANCELLED)
    # A NEW order keeps NEW; a cancelled quantity already there is converted, not counted again.
    new = table((Side.BUY, 100), status=Status.NEW)
    new, _ = o.qty_cancelled(new, 0, 40, "insufficient_cash")
    state, events = o.rebase(new, 0, Fraction(2, 1), 1)
    assert (quantities(state), told(events)) == (
        (200, 0, 80, 120),
        [("order_rebased", None, 0, "NEW")],
    )


def test_each_event_carries_the_orders_quantities_after_it() -> None:
    # #921: `orders.parquet` writes the four quantities of every event (5.9.1), so the event
    # holds them as they stand after it: a fill, a cut for cash, a rebase and an end.
    state = table((Side.BUY, 100))
    state, filled = o.fill(state, 0, 30)
    state, cut = o.qty_cancelled(state, 0, 10, "insufficient_cash")
    state, rebased = o.rebase(state, 0, Fraction(1, 2), 1)
    state, ended = o.cancel(state, 0, "replaced")
    assert [e.quantities for e in (filled, cut, *rebased, ended)] == [
        (100, 30, 0, 70), (100, 30, 10, 60), (50, 15, 5, 30), (50, 15, 35, 0)]  # fmt: skip
    assert ended.quantities == quantities(state)


def test_rebase_of_partly_filled_orders() -> None:
    # #914's cases to cover: 100 with 40 filled across a 2-for-1 split is 200 / 80 / 0 / 120;
    # 10 with 5 filled across a 1-for-3 consolidation is 3 / 1 / 1 / 1, the 1 `split_fraction`.
    cases = ((100, 40, Fraction(2, 1), (200, 80, 0, 120), None),
             (10, 5, Fraction(1, 3), (3, 1, 1, 1), "split_fraction"))  # fmt: skip
    for asked, filled, ratio, after, reason in cases:
        state, _ = o.fill(table((Side.BUY, asked)), 0, filled)
        state, events = o.rebase(state, 0, ratio, 1)
        assert (quantities(state), told(events)) == (
            after, [("order_rebased", reason, after[2], "PARTIALLY_FILLED")])  # fmt: skip
    # #914 Decisions, 18: 4 with 3 filled, 1-for-3, is 1 / 1 / 0 / 0 and ends FILLED; nothing
    # went to `cancelled_qty`, so neither event carries a reason.
    state, _ = o.fill(table((Side.BUY, 4)), 0, 3)
    state, events = o.rebase(state, 0, Fraction(1, 3), 1)
    assert (quantities(state), told(events)) == ((1, 1, 0, 0), [
        ("order_rebased", None, 0, "PARTIALLY_FILLED"), ("FILLED", None, 0, "FILLED")])  # fmt: skip


def test_rebase_to_nothing_ends_cancelled() -> None:
    # G-122 (c): 9 shares 1-for-100 is 0 / 0 / 0 / 0, and the order ends CANCELLED, not FILLED;
    # nothing went to `cancelled_qty`, so the rebase itself carries no reason.
    state, events = o.rebase(table((Side.BUY, 9)), 0, Fraction(1, 100), 1)
    assert quantities(state) == (0, 0, 0, 0)
    assert told(events) == [("order_rebased", None, 0, "ACCEPTED"),
                            ("CANCELLED", "split_fraction", 0, "CANCELLED")]  # fmt: skip
    # 10 in lots of 10 at 1-for-3 is 3 / 0 / 3 / 0: both events name the fraction.
    state, events = o.rebase(table((Side.BUY, 10)), 0, Fraction(1, 3), 10)
    assert (quantities(state), [e.reason for e in events]) == (
        (3, 0, 3, 0), ["split_fraction", "split_fraction"])  # fmt: skip
    with pytest.raises(AssertionError, match="is not rebased"):
        o.rebase(state, 0, Fraction(2, 1), 1)  # an ended order
    # A price, or an exit order's size (5.6.2a (3)), is not converted here: it stops.
    limit = replace(table((Side.BUY, 10)), order_type=np.array([OrderType.LIMIT], np.int8))
    exit_ = replace(table((Side.BUY, 10)), order_purpose=np.array([Purpose.EXIT], np.int8))
    for other in (limit, exit_):
        with pytest.raises(NotImplementedError, match=r"across a share event: T3\.6"):
            o.rebase(other, 0, Fraction(2, 1), 1)
