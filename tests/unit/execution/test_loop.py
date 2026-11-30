"""Spec 5.6.3: the session loop's skeleton, the seven phases in order (T3.4, #911). Two
instruments X and Y in won; every expected number is written by hand."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

import nexusbt as nx
from nexusbt.accounting import AccountState
from nexusbt.contracts import ExecutionAtPolicy, OrderTypePolicy, Phase, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._loop import PHASES, one_reason
from nexusbt.execution._orders import At, Side, Status, Tif

pytestmark = pytest.mark.unit
NAN = float("nan")


def session(n: int, opens: list[float], closes: list[float], marks: list[float] | None = None,
            weight: list[float] | None = None) -> SessionInputs:  # fmt: skip
    """Session `n`: the opens and closes of X and Y, and the valuation prices where a close is
    missing."""
    target = None if weight is None else np.array(weight)
    return SessionInputs(n, np.array(opens), np.array(closes), np.array(marks or closes),
                         np.ones(2, np.int64), 0, target)  # fmt: skip


def run(state: AccountState, config: SimConfig, *sessions: SessionInputs) -> StepResult:
    for inputs in sessions:
        result = step_session(state, inputs, config)
        state = result.state
    return result


def told(result: StepResult) -> list[tuple[str, int, str, str | None, int]]:
    return [(p.name, e.order_seq, e.kind, e.reason, e.qty) for p, e in result.events]


def quantities(state: AccountState, row: int) -> tuple[int, ...]:
    return tuple(int(getattr(state, f"order_{k}_qty")[row])
                 for k in ("requested", "filled", "cancelled", "remaining"))  # fmt: skip


def test_phase_order_skeleton() -> None:
    assert [p.name for p in PHASES] == ["SESSION_START", "OPEN", "INTRADAY", "CLOSE_FILL",
                                        "CLOSE_MARK", "DECISION", "SESSION_END"]  # fmt: skip
    assert list(PHASES) == sorted(Phase)
    config, start = SimConfig(), AccountState.start(2, 1_000_000)
    # Session 1: 1,000,000 won, half into X at 100. The order is made at the decision, last.
    decided = session(1, [100, 50], [100, 50], weight=[0.5, 0])
    one = step_session(start, decided, config)
    assert [len(s.order_seq) for s in one.after] == [0, 0, 0, 0, 0, 1, 1]
    assert (one.events, one.value_minor, quantities(one.state, 0)) == (
        (), 1_000_000, (5_000, 0, 0, 5_000))  # fmt: skip
    made = one.state
    assert (made.order_status[0], made.order_at[0], made.order_tif[0]) == (
        Status.NEW, At.OPEN, Tif.GTC)  # fmt: skip
    assert (made.order_eligible_from_session[0], made.order_max_age_sessions[0]) == (2, 20)
    # Session 2: accepted at the start, filled at the open of 102, valued at the close of 110;
    # then the decision moves the half to Y at 50: V = 490,000 + 5,000 x 110 = 1,040,000.
    two = step_session(made, session(2, [102, 50], [110, 50], weight=[0, 0.5]), config)
    assert told(two) == [("SESSION_START", 0, "ACCEPTED", None, 0),
                         ("OPEN", 0, "fill", None, 5_000)]  # fmt: skip
    assert [s.cash_minor for s in two.after] == [1_000_000, *[490_000] * 6]
    assert [int(s.qty[0]) for s in two.after] == [0, *[5_000] * 6]
    assert two.value_minor == 1_040_000
    assert two.state.order_side.tolist() == [Side.BUY, Side.SELL, Side.BUY]
    assert two.state.order_requested_qty.tolist() == [5_000, 5_000, 10_400]
    # Session 3: X's bar has no open, so its sell waits and is one session older; the buy of Y fills
    # at 40 from the cash there is: 490,000 - 416,000.
    halted = session(3, [NAN, 40], [NAN, 40], [110, 40])
    three = step_session(two.state, halted, config)
    assert told(three) == [("SESSION_START", 1, "ACCEPTED", None, 0),
                           ("SESSION_START", 2, "ACCEPTED", None, 0),
                           ("OPEN", 1, "blocked", "no_open", 5_000),  # #912; #914, 21
                           ("OPEN", 2, "fill", None, 10_400)]  # fmt: skip
    assert (three.state.cash_minor, three.value_minor) == (74_000, 1_040_000)
    assert three.state.order_age_sessions.tolist() == [0, 1, 0]
    # At 50 the buy would take 520,000 from 490,000: it is scaled to the cash (#913), 9,800
    # bought for 490,000 and 600 cancelled, not a debt.
    tight = step_session(two.state, session(3, [NAN, 50], [NAN, 50], [110, 50]), config)
    assert told(tight)[-2:] == [("OPEN", 2, "fill", None, 9_800),
                                ("OPEN", 2, "qty_cancelled", "insufficient_cash", 600)]  # fmt: skip
    assert (tight.state.cash_minor, quantities(tight.state, 2)) == (0, (10_400, 9_800, 600, 0))
    # An order at the close fills in `close_fill`, at the close.
    at_close = SimConfig(at=ExecutionAtPolicy.CLOSE)
    late = run(start, at_close, decided, session(2, [90, 50], [80, 50]))
    assert told(late)[1] == ("CLOSE_FILL", 0, "fill", None, 5_000)
    assert late.state.cash_minor == 600_000
    # A new decision replaces what waits (5.6.3 (7)): 0.3 of 1,000,000 at the stale 100.
    off = [NAN, 50]
    again = run(start, config, decided, session(2, off, off, [100, 50], weight=[0.3, 0]))
    assert told(again) == [("SESSION_START", 0, "ACCEPTED", None, 0),
                           ("DECISION", 0, "CANCELLED", "replaced", 5_000)]  # fmt: skip
    assert (quantities(again.state, 0), quantities(again.state, 1)) == (
        (5_000, 0, 5_000, 0), (3_000, 0, 0, 3_000))  # fmt: skip
    # Expiry at `close_mark`: a day order at the end of its session, a GTC order at its age.
    day = run(start, replace(config, tif="day"), decided, session(2, off, off, [100, 50]))
    assert told(day)[1:] == [("OPEN", 0, "blocked", "no_open", 5_000),  # before `EXPIRED`
                             ("CLOSE_MARK", 0, "EXPIRED", "day_end", 5_000)]  # fmt: skip
    wait = session(2, off, off, [100, 50]), session(3, off, off, [100, 50])
    old = run(start, replace(config, max_age_sessions=2), decided, *wait)
    assert told(old) == [("OPEN", 0, "blocked", "no_open", 5_000),
                         ("CLOSE_MARK", 0, "EXPIRED", "max_age", 5_000)]  # fmt: skip
    assert (quantities(old.state, 0), int(old.state.order_age_sessions[0])) == (
        (5_000, 0, 5_000, 0), 2)  # fmt: skip
    ageless = run(start, replace(config, max_age_sessions=None), decided, *wait)
    assert told(ageless) == [("OPEN", 0, "blocked", "no_open", 5_000)]  # it waits, not ends
    # `decision_price` is the price the quantity was sized with (#911 Decisions): 10 X held,
    # no bar on the day of the decision, the last close 12,000, X out of the target.
    held = replace(AccountState.start(2, 0), qty=np.array([10, 0]), sellable_qty=np.array([10, 0]))
    sold = step_session(held, session(1, off, off, [12_000, 50], weight=[0, 0]), config)
    assert (sold.state.order_side.tolist(), quantities(sold.state, 0)) == (
        [Side.SELL], (10, 0, 0, 10))  # fmt: skip
    assert sold.state.order_decision_price.tolist() == [12_000.0]
    # What the skeleton does not do yet stops the run.
    with pytest.raises(NotImplementedError, match="the ruin check"):
        step_session(AccountState.start(2, 0), decided, config)
    code = np.array([1], np.int8)  # a limit order, an exit order
    for other in (replace(made, order_type=code), replace(made, order_purpose=code)):
        with pytest.raises(NotImplementedError, match="limit, stop and exit orders"):
            step_session(other, decided, config)
    short = session(1, [100, 50], [100, 50], weight=[-0.5, 0])
    asked = (decided, replace(config, order_type=OrderTypePolicy.LIMIT)), (short, config), (
        decided, replace(config, information_lag_sessions=1))  # fmt: skip
    for inputs, knobs in asked:
        with pytest.raises(NotImplementedError, match="limit orders, an information lag and short"):
            step_session(start, inputs, knobs)
    with pytest.raises(AssertionError, match="session 1: a holding has no valuation price"):
        step_session(held, session(1, off, off), config)  # 10 X held, no price for X
    owed = replace(start, entitlement_qty=np.array([10]))  # of unknown amount: left out of V
    assert step_session(owed, decided, config).value_minor == 1_000_000
    # `import nexusbt` binds the name (#911 Decisions).
    assert str(nx.describe(nx.execution)).startswith("Status           | Allowed transitions")


def test_one_reason_reads_a_rebase_that_cancelled() -> None:
    # 5.6.2: a session's `blocked` is not recorded where quantity left the order; a rebase is
    # such an event only with `split_fraction` (#914 Decisions, 6).
    waits = o.OrderEvent(0, "blocked", "halted", 0, Status.ACCEPTED)
    for reason, kept in ((None, 2), ("split_fraction", 1)):
        rebased = o.OrderEvent(0, "order_rebased", reason, int(reason is not None), Status.ACCEPTED)
        events = [(Phase.SESSION_START, rebased), (Phase.OPEN, waits)]
        assert len(one_reason(events)) == kept
        assert one_reason(events)[0] == (Phase.SESSION_START, rebased)


def test_one_reason_keeps_every_quantity_event() -> None:
    # #918 Decisions, 5: a buy of 105 rebased by a 1-for-10 consolidation to 10, 5 to
    # `split_fraction`; the cash buys 8 at the open and 2 go to `insufficient_cash`. Both
    # rows stay, adding to the 7 cancelled; the last is the session's reason, the reports'.
    e = o.OrderEvent
    rebased = (Phase.SESSION_START, e(0, "order_rebased", "split_fraction", 5, Status.ACCEPTED))
    bought = (Phase.OPEN, e(0, "fill", None, 8, Status.PARTIALLY_FILLED))
    short = (Phase.OPEN, e(0, "qty_cancelled", "insufficient_cash", 2, Status.FILLED))
    kept = one_reason([rebased, bought, short])
    assert kept == (rebased, bought, short)
    assert sum(ev.qty for _, ev in kept if ev.reason) == 7
    # A consolidation that takes an order of 5 to 0: its rebase (5) and its end (0) both stay.
    to_zero = [
        (Phase.SESSION_START, e(3, "order_rebased", "split_fraction", 5, Status.ACCEPTED)),
        (Phase.SESSION_START, e(3, "CANCELLED", "split_fraction", 0, Status.CANCELLED)),
    ]
    assert one_reason(to_zero) == tuple(to_zero)
    # An exit order resized smaller is such an event too (5.6.2): a `blocked` one is dropped.
    resized = (Phase.SESSION_START, e(4, "exit_resized", "exit_resized", 30, Status.ACCEPTED))
    blocked = (Phase.OPEN, e(4, "blocked", "halted", 70, Status.ACCEPTED))
    assert one_reason([resized, blocked]) == (resized,)
    # #914's note: a rebase with no reason, then 50 of a sell blocked as `not_sellable`: the
    # rebase moved no quantity out, so the `blocked` event is the reason, and both are kept.
    plain = (Phase.SESSION_START, e(1, "order_rebased", None, 0, Status.ACCEPTED))
    sellable = (Phase.OPEN, e(1, "fill", None, 100, Status.PARTIALLY_FILLED))
    over = (Phase.OPEN, e(1, "blocked", "not_sellable", 50, Status.PARTIALLY_FILLED))
    assert one_reason([plain, sellable, over]) == (plain, sellable, over)
    # A halted order of 100 that a new decision replaces: its `CANCELLED` event, no `blocked`.
    halted = (Phase.OPEN, e(2, "blocked", "halted", 100, Status.ACCEPTED))
    replaced = (Phase.DECISION, e(2, "CANCELLED", "replaced", 100, Status.CANCELLED))
    assert one_reason([halted, rebased, replaced]) == (rebased, replaced)


def test_new_stock_dividend_shares_sell_at_the_pay_dates_open() -> None:
    # #914 Decisions, 1: 100 shares of X and 10 new ones by a stock dividend, locked until
    # session 4, the pay date's; a sell of 110 decided the evening before fills 110 at that
    # open, at 10,000 won.
    held = replace(AccountState.start(2, 0), qty=np.array([110, 0]),
                   sellable_qty=np.array([100, 0]),
                   locked_until_session=np.array([4, -1], np.int32))  # fmt: skip
    held = o.add(held, instrument_idx=0, side=Side.SELL, requested_qty=110,
                 decision_price=1e4, eligible_from_session=4)  # fmt: skip
    paid = step_session(held, session(4, [10_000, 50], [10_000, 50]), SimConfig())
    assert told(paid) == [("SESSION_START", 0, "ACCEPTED", None, 0), ("OPEN", 0, "fill", None, 110)]
    assert [int(s.sellable_qty[0]) for s in paid.after[:2]] == [110, 0]
    assert (paid.state.cash_minor, int(paid.state.qty[0])) == (1_100_000, 0)
    assert paid.state.locked_until_session.tolist() == [-1, -1]
    # A session earlier the 10 are still locked: `session_start` leaves 100 sellable.
    early = replace(held, order_eligible_from_session=np.array([5], np.int32))
    kept = step_session(early, session(3, [10_000, 50], [10_000, 50]), SimConfig()).state
    assert (int(kept.sellable_qty[0]), int(kept.locked_until_session[0])) == (100, 4)
