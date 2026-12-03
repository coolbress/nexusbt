"""A saved backtest's `daily.parquet` (spec 5.9.1; #921): a market's row a session, its values
at the close and the nine lines of its bridge, read from the run's `account_events` (INV-16)."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING

import pyarrow as pa

from nexusbt.accounting import AccountState, _state, bridge_of
from nexusbt.artifacts._tables import DAILY

if TYPE_CHECKING:
    from nexusbt.contracts import MarketView
    from nexusbt.execution import SimResult

#: `daily.parquet`'s cost columns and the `orders.parquet` columns each sums (5.9.1): 0 until
#: the cost rules are built (#841).
_COSTS = {"cost_commission": "commission_minor", "cost_tax": "tax_minor",
          "cost_spread": "spread_cost_minor", "cost_impact": "impact_cost_minor",
          "cost_other": "other_cost_minor",
          "cost_provisional": "provisional_cost_minor"}  # fmt: skip


def daily_table(events: pa.Table, orders: pa.Table, result: SimResult, view: MarketView,
                dates: Sequence[dt.date], decided: Collection[dt.date],
                initial: AccountState) -> pa.Table:  # fmt: skip
    """The rows of `dates`, the sessions the metrics read, one each, `scope` the market (#921
    Decisions, 11). `nav_decision` is the value a decision reads, `nav_economic` that and the
    amounts after the fact of the entitlements of unknown amount (5.6.9); `decision_value` is
    there at a decision's session only; `ret` is against the session before, 0 on the first
    row and null after a NAV of 0 or less (#919 Decisions, 6). The bridge is of the change
    from the session before, the run starting with its cash only; each day's nine lines sum to
    the change of `nav_economic`, or the run stops (INV-06)."""
    if initial.qty.any() or initial.receivable_amount_minor.any():
        raise AssertionError("a run starts with its cash only")
    rows: dict[dt.date, list[tuple[str, int, float]]] = {}
    for r in events.to_pylist():
        rows.setdefault(r["session_date"], []).append(
            (r["kind"], r["amount_minor"], r["amount_unrounded"])
        )
    costs: dict[dt.date, dict[str, int]] = {}
    for r in orders.to_pylist():
        if r["event_kind"] == "fill":
            paid = costs.setdefault(r["session_date"], dict.fromkeys(_COSTS, 0))
            for name, column in _COSTS.items():
                paid[name] += r[column] or 0
    wanted, found = set(dates), list[dict[str, object]]()
    before_pos, before_nav = 0, initial.cash_minor
    for t, step in zip(result.sessions, result.steps, strict=True):
        day, s = view.calendar[t], step.state
        positions = int(_state.position_values(s.qty, step.mark, view.minor_unit).sum())
        unknown = int(s.entitlement_amount_minor.sum())
        nav = step.value_minor + unknown
        lines = bridge_of(positions - before_pos, rows.get(day, []))
        if lines.total != nav - before_nav:
            raise AssertionError(f"{day}: the bridge sums to {lines.total}, the NAV changed"
                                 f" by {nav - before_nav}")  # fmt: skip
        if day in wanted:
            ret = None if before_nav <= 0 else nav / before_nav - 1.0
            found.append({
                "valuation_date": day, "scope": view.market, "ccy": view.currency,
                "nav_economic": nav, "nav_decision": step.value_minor,
                "decision_value": step.value_minor if day in decided else None,
                "cash": s.cash_minor, "positions_value": positions,
                "receivables": int(s.receivable_amount_minor.sum()),
                "unknown_entitlements": unknown, "ret": 0.0 if not found else ret,
                **costs.get(day, dict.fromkeys(_COSTS, 0)), "sleeve_weight": 1.0,
                **{f"bridge_{k}": v for k, v in dataclasses.asdict(lines).items()},
            })  # fmt: skip
        before_pos, before_nav = positions, nav
    return pa.Table.from_pylist(found, schema=DAILY)
