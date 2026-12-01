"""`simulate` (2.4, 5.6.3; #918): one sleeve of one market through the session loop, session
by session, `Feed` giving each session's inputs and the targets their decisions' weights."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import TYPE_CHECKING, Any

import numpy as np

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import Phase
from nexusbt.execution._feed import Feed
from nexusbt.execution._loop import Partial, StepResult, finish, run_phases, step_session
from nexusbt.execution._orders import Side, Status

if TYPE_CHECKING:
    import numpy.typing as npt

    from nexusbt.accounting import AccountState
    from nexusbt.contracts import EventSink, MarketView, TargetFrame
    from nexusbt.execution import SimConfig


@dataclasses.dataclass(frozen=True, slots=True)
class SimResult:
    """The run: the state after its last session, and each session's `StepResult`, in order,
    with its calendar position. The end of the run (5.6.14): what is left, `final_open_orders`,
    `unpaid_receivables` and `pending_entitlements`, which `metrics.json` holds; no forced
    liquidation."""

    state: AccountState
    sessions: tuple[int, ...]
    steps: tuple[StepResult, ...]
    instruments: tuple[str, ...] = ()

    @property
    def final_open_orders(self) -> list[dict[str, Any]]:
        """The orders that can still fill: their sequence, instrument, side, status and
        remaining quantity, in the order table's order."""
        s = self.state
        return [{"order_seq": int(s.order_seq[k]), ID: self.instruments[s.order_instrument_idx[k]],
                 "side": Side(int(s.order_side[k])).name.lower(),
                 "status": Status(int(s.order_status[k])).name,
                 "remaining_qty": int(s.order_remaining_qty[k])}
                for k in np.flatnonzero(s.order_remaining_qty > 0).tolist()]  # fmt: skip

    @property
    def unpaid_receivables(self) -> list[dict[str, Any]]:
        """The receivables not yet paid: instrument, amount in minor units, pay session. A
        payable still owed is a row of negative amount (#919 Decisions, 2); an amount of 0
        owes nothing and is not listed."""
        s = self.state
        return [{ID: self.instruments[s.receivable_instrument_idx[k]],
                 "amount_minor": int(s.receivable_amount_minor[k]),
                 "pay_session": int(s.receivable_pay_session[k])}
                for k in np.flatnonzero(s.receivable_amount_minor).tolist()]  # fmt: skip

    @property
    def pending_entitlements(self) -> list[dict[str, Any]]:
        """The entitlements still waiting: instrument, shares, and an empty amount, the run
        having known none. The amount found after the fact is for reports (5.6.9) and is
        not written here."""
        s = self.state
        return [{ID: self.instruments[i], "qty": int(q), "amount_minor": None}
                for i, q in zip(s.entitlement_instrument_idx.tolist(),
                                s.entitlement_qty.tolist(), strict=True)]  # fmt: skip


def _day(decision_id: str) -> dt.date:
    """The session date of a decision, from its id `{sleeve}:{YYYYMMDD}:{clock}` (5.1.3)."""
    return dt.datetime.strptime(decision_id.split(":")[1], "%Y%m%d").date()


def weights(targets: TargetFrame, market: MarketView) -> dict[int, npt.NDArray[np.float64]]:
    """Each decision's final weights, one cell per instrument of `market`, by the calendar
    position of its session. A decision with no row (no finite score) is all 0: every holding
    is out of its target (5.6.7). A decision outside the run, or a row of a name the market
    block does not hold, is an engine bug."""
    position = {day: t for t, day in enumerate(market.calendar)}
    column = {name: j for j, name in enumerate(market.instruments)}
    last = market.first + len(market.open_price)
    found: dict[int, npt.NDArray[np.float64]] = {}
    for decision_id in targets.coverage["decision_id"].to_pylist():
        t = position.get(_day(decision_id), -1)
        if not market.first <= t < last:
            raise AssertionError(f"decision {decision_id} is outside the run")
        found[t] = np.zeros(len(market.instruments))
    for row in targets.table.select(["session_date", ID, "final_weight"]).to_pylist():
        if row[ID] not in column:
            raise AssertionError(f"a target of {row[ID]}, which the market block does not hold")
        found[position[row["session_date"]]][column[row[ID]]] = row["final_weight"]
    return found


def simulate(targets: TargetFrame, market: MarketView, config: SimConfig,
             initial: AccountState, sink: EventSink) -> SimResult:  # fmt: skip
    """Every session of `market` from its first, `initial` the account at the run's start. The
    last session stops after `close_mark`, its decision not run (5.6.14, #918 Decisions, 9).
    `sink` receives nothing yet: the events' files are T3.14a's (#921)."""
    feed, state = Feed(market), initial
    decided = weights(targets, market)
    sessions = range(market.first, market.first + len(market.open_price))
    steps = []
    for t in sessions:
        if t < sessions[-1]:
            result = step_session(state, feed.inputs(t, state, decided.get(t)), config)
        else:  # no decision: its weights are not read, nor priced
            inputs = feed.inputs(t, state)
            valued = run_phases(Partial(state), inputs, config, Phase.CLOSE_MARK)
            result = finish(valued, inputs, Phase.CLOSE_MARK)
        feed.seen(result)
        steps.append(result)
        state = result.state
    return SimResult(state, tuple(sessions), tuple(steps), market.instruments)
