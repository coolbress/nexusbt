"""`simulate` (2.4, 5.6.3; #918): one sleeve of one market through the session loop, session
by session, `Feed` giving each session's inputs and the targets their decisions' weights."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import TYPE_CHECKING

import numpy as np

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.execution._feed import Feed
from nexusbt.execution._loop import StepResult, step_session

if TYPE_CHECKING:
    import numpy.typing as npt

    from nexusbt.accounting import AccountState
    from nexusbt.contracts import EventSink, MarketView, TargetFrame
    from nexusbt.execution import SimConfig


@dataclasses.dataclass(frozen=True, slots=True)
class SimResult:
    """The run: the state after its last session, and each session's `StepResult`, in order,
    with its calendar position. The end of the run's report (5.6.14) is T3.12's last pull
    request's."""

    state: AccountState
    sessions: tuple[int, ...]
    steps: tuple[StepResult, ...]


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
    """Every session of `market` from its first, `initial` the account at the run's start.
    `sink` receives nothing yet: the events' files are T3.14a's (#921)."""
    feed, state = Feed(market), initial
    decided = weights(targets, market)
    sessions = range(market.first, market.first + len(market.open_price))
    steps = []
    for t in sessions:
        result = step_session(state, feed.inputs(t, state, decided.get(t)), config)
        feed.seen(result)
        steps.append(result)
        state = result.state
    return SimResult(state, tuple(sessions), tuple(steps))
