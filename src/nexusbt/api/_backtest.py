"""A single-market backtest (3.8, 5.7; T3.13c, #919): here, what the six metrics read of a
run, its valuation series and each rebalance's turnover."""

from __future__ import annotations

import datetime as dt
import functools
import operator
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nexusbt.accounting import _state
from nexusbt.execution._simulate import weights
from nexusbt.research._metrics import turnover

if TYPE_CHECKING:
    from nexusbt.contracts import MarketView, TargetFrame
    from nexusbt.execution import SimResult


@dataclass(frozen=True, slots=True)
class Series:
    """The valuation series, `nav_economic` in minor units by session date, the turnover of
    each rebalance, in date order, and the sessions of the decisions run: not the last
    session's (5.6.14), nor a ruined sleeve's (5.6.7)."""

    dates: tuple[dt.date, ...]
    nav: tuple[int, ...]
    turnovers: tuple[float, ...]
    decided: frozenset[dt.date] = frozenset()


def _total(values: Sequence[float]) -> float:
    return functools.reduce(operator.add, values, 0.0)  # a left fold (5.3.10)


def series(run: SimResult, targets: TargetFrame, market: MarketView) -> Series:
    """From the session of the first decision, whose NAV is the initial funding (5.6.9's
    `inception_ts`, G-119 (f)), each session's `nav_economic` at its close; empty with no
    decision. One turnover per rebalance the run makes, the last session's decision not being
    run (5.6.14): from the weights held at that close, a receivable counted with the cash
    (#919 Decisions, 4), to the decision's final target. A ruined sleeve's decision, and one
    of a sleeve worth 0 or less that holds nothing of value, is none."""
    decided = weights(targets, market)
    dates: list[dt.date] = []
    nav: list[int] = []
    turnovers: list[float] = []
    ran: set[dt.date] = set()  # the sessions of the decisions run
    for t, step in zip(run.sessions, run.steps, strict=True):
        if not decided or t < min(decided):
            continue
        dates.append(market.calendar[t])
        # the decision's V, and what an entitlement of unknown amount turned out to be
        nav.append(step.value_minor + int(step.state.entitlement_amount_minor.sum()))
        if t in decided and t != run.sessions[-1]:
            held = _state.position_values(step.state.qty, step.mark, market.minor_unit)
            # no rebalance: a ruined sleeve's decision is skipped (5.6.7), and one worth 0 or
            # less that holds nothing of value trades nothing
            if step.state.ruined:
                continue
            ran.add(market.calendar[t])
            if step.value_minor <= 0 and not held.any():
                continue
            if step.value_minor <= 0:  # a holding sold with a payable as large: no weights
                raise NotImplementedError("the turnover of a rebalance at a value of 0 or less")
            before = (held / step.value_minor).tolist()
            after = decided[t].tolist()
            # all that is not a holding is cash, in V as in the target
            turnovers.append(turnover(before, 1 - _total(before), after, 1 - _total(after)))
    return Series(tuple(dates), tuple(nav), tuple(turnovers), frozenset(ran))
