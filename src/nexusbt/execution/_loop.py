"""The session loop's skeleton (spec 5.6.3): the seven phases of one session, in order.

Market orders at no cost. What a phase does not do yet raises `NotImplementedError` where a
run would otherwise go on wrongly, or is named in its function: the fill's `avg_cost` and
tradability rules (T3.5c), the cash allocation (T3.5d), limit and stop orders (T3.6), costs
(T3.8), corporate actions and receivables, the ruin check, the `blocked` events.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np

from nexusbt.accounting import AccountState, _state
from nexusbt.contracts import OrderTypePolicy, Phase, SessionInputs
from nexusbt.execution import _orders as o
from nexusbt.execution import _step
from nexusbt.execution._orders import At, OrderEvent, OrderType, Purpose, Status, Tif
from nexusbt.execution._sizing import place, target_shares

if TYPE_CHECKING:
    from nexusbt.execution import SimConfig

Made = tuple[AccountState, list[OrderEvent]]
_WAITING = (Status.ACCEPTED, Status.TRIGGERED, Status.PARTIALLY_FILLED)


@dataclasses.dataclass(frozen=True, slots=True)
class StepResult:
    """One session: the state after it, the state after each phase (by `Phase`), the order
    events with the phase that made each, and the sleeve's value at `close_mark` in minor
    units, which is the decision's V."""

    state: AccountState
    after: tuple[AccountState, ...]
    events: tuple[tuple[Phase, OrderEvent], ...]
    value_minor: int


def value_minor(state: AccountState, session: SessionInputs) -> int:
    """Cash and each holding at the session's valuation price (5.6.9's `decision_value` of a
    sleeve that is owed nothing)."""
    if len(state.receivable_kind) or len(state.entitlement_qty):
        raise NotImplementedError("receivables and entitlements in the session loop")
    if not (session.mark[state.qty != 0] > 0).all():  # NaN is not above 0
        raise AssertionError(f"session {session.session}: a holding has no valuation price")
    held = _state.position_values(state.qty, session.mark, session.minor_unit)
    return state.cash_minor + int(held.sum())


def _rows(state: AccountState, *statuses: Status) -> list[int]:
    """The rebalance orders at one of `statuses`, in the table's order."""
    at = np.isin(state.order_status, statuses) & (state.order_purpose == Purpose.REBALANCE)
    return np.flatnonzero(at).tolist()


def _session_start(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """(0) the accrual, which books nothing in M1b (#901); then an order is `ACCEPTED` at the
    start of its `eligible_from_session`. Corporate actions and receivables are not here."""
    events = []
    for row in _rows(state, Status.NEW):
        if state.order_eligible_from_session[row] <= session.session:
            state, event = o.move(state, row, Status.ACCEPTED)
            events.append(event)
    return state, events


def _fills(at: At) -> Callable[[AccountState, SessionInputs, SimConfig], Made]:
    """`open` or `close_fill`: the market orders of that phase, each at the phase's raw price."""

    def run(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
        price = session.open_price if at is At.OPEN else session.close_price
        qty = _step.fillable(state.order_status, state.order_type, state.order_at,
                             state.order_eligible_from_session, state.order_remaining_qty,
                             state.order_instrument_idx, price, session.session, at)  # fmt: skip
        cash = _step.cash_amounts(state.order_side, qty, price[state.order_instrument_idx],
                                  session.minor_unit)  # fmt: skip
        order = _step.fill_order(state.order_side, state.order_purpose, state.order_instrument_idx)
        events = []
        for row in (int(r) for r in order if qty[r] > 0):
            left, short = _state.book(state.cash_minor, int(cash[row]))
            if short:
                raise NotImplementedError("a buy beyond the cash: the allocation of T3.5d")
            state, event = o.fill(state, row, int(qty[row]))
            state = dataclasses.replace(state, cash_minor=left)
            events.append(event)
        return state, events

    return run


def _intraday(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """Limit, stop and stop_limit orders by the H/L rules: none exists before T3.6, and no
    exit order, which the other phases would pass over."""
    live = np.isin(state.order_status, (Status.NEW, *_WAITING))
    other = (state.order_type != OrderType.MARKET) | (state.order_purpose != Purpose.REBALANCE)
    if (live & other).any():
        raise NotImplementedError("limit, stop and exit orders: T3.6")
    return state, []


def _close_mark(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """The expiry (5.6.3 (6)): what remains of a day order is `EXPIRED`; a rebalance GTC order
    is one session older and `EXPIRED` on reaching its `max_age_sessions`. The valuation is
    `value_minor`; the trailing basis and the ruin check are not here."""
    waiting = _rows(state, *_WAITING)
    age = state.order_age_sessions.copy()
    age[waiting] += state.order_tif[waiting] == Tif.GTC
    state = dataclasses.replace(state, order_age_sessions=age)
    events = []
    for row in waiting:
        oldest = int(state.order_max_age_sessions[row])
        day = state.order_tif[row] == Tif.DAY
        if day or 0 <= oldest <= age[row]:
            state, event = o.end(state, row, Status.EXPIRED, "day_end" if day else "max_age")
            events.append(event)
    return state, events


def _decision(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """With a target: the remaining rebalance orders are `CANCELLED(replaced)`, and the order
    intents of 5.6.7 join the table, sized with V and the valuation prices of this session."""
    if session.weight is None:
        return state, []
    market = config.order_type is OrderTypePolicy.MARKET and not config.information_lag_sessions
    if not market or (session.weight < 0).any():
        raise NotImplementedError("limit orders, an information lag and short targets")
    value = value_minor(state, session)
    if value <= 0:
        raise NotImplementedError("a sleeve worth 0 or less at a decision: the ruin check")
    events = []
    for row in _rows(state, Status.NEW, *_WAITING):
        state, event = o.end(state, row, Status.CANCELLED, "replaced")
        events.append(event)
    target = target_shares(session.weight, value, session.mark, session.lot, session.minor_unit,
                           config.cost_reserve_bps)  # fmt: skip
    oldest = -1 if config.max_age_sessions is None else config.max_age_sessions
    state = place(state, target, session.mark, session.session + 1, at=At[config.at.name],
                  tif=Tif[config.tif.upper()], max_age_sessions=oldest)  # fmt: skip
    return state, events


def _session_end(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """The state is recorded: a candidate point for a checkpoint (T3.3's `dump`)."""
    return state, []


#: 5.6.3: `session_start < open < intraday < close_fill < close_mark < decision < session_end`.
PHASES: dict[Phase, Callable[[AccountState, SessionInputs, SimConfig], Made]] = {
    Phase.SESSION_START: _session_start, Phase.OPEN: _fills(At.OPEN), Phase.INTRADAY: _intraday,
    Phase.CLOSE_FILL: _fills(At.CLOSE), Phase.CLOSE_MARK: _close_mark,
    Phase.DECISION: _decision, Phase.SESSION_END: _session_end,
}  # fmt: skip


def step_session(state: AccountState, orders: None, session: SessionInputs,
                 config: SimConfig) -> StepResult:  # fmt: skip
    """One session of one sleeve through the seven phases. `orders` is 2.4's argument and is
    `None`: the order table is in the state (5.6.1)."""
    after, events = [], []
    for phase, run in PHASES.items():
        state, made = run(state, session, config)
        after.append(state)
        events += [(phase, event) for event in made]
    return StepResult(state, tuple(after), tuple(events), value_minor(state, session))
