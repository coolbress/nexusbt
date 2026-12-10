"""A saved backtest's `orders.parquet` (spec 5.9.1; #921): the loop's order events, one row
each, and a `created` row for each order at the decision that made it; its
`account_events.parquet`; and its `decisions.parquet` (#1036)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

from nexusbt.accounting import AccountState, _journal
from nexusbt.api._record import masked_text
from nexusbt.artifacts._tables import ACCOUNT_EVENTS, DECISIONS, ORDERS
from nexusbt.contracts import ID_COLUMN, DecisionContext, DecisionGrid, MarketView, Phase
from nexusbt.execution._orders import NO_ORDER, OrderEvent, OrderType, Purpose, Side, Status, Tif

if TYPE_CHECKING:
    from nexusbt.data._calendar import Calendar
    from nexusbt.execution import SimResult

#: The loop's event names that 5.9.1 spells another way: a status it enters is `accepted` or
#: `triggered`, and an end status is `status`, with the status in its own column.
_KIND = {"ACCEPTED": "accepted", "TRIGGERED": "triggered", **dict.fromkeys(
    ("FILLED", "CANCELLED", "EXPIRED", "REJECTED"), "status")}  # fmt: skip
_KINDS = frozenset(("created", "accepted", "triggered", "fill", "blocked", "qty_cancelled",
                    "exit_resized", "order_rebased", "price_rounded", "status",
                    "order_suppressed"))  # fmt: skip
#: #921 Decisions, 8: the time of each phase, of the three the spec has.
_AT_OPEN = (Phase.SESSION_START, Phase.OPEN)
_BUYING = (Side.BUY, Side.BUY_TO_COVER)


def _id(*parts: object) -> str:
    """The first 16 characters of the sha256 of `parts`, as 5.6.2's `order_id` is taken."""
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]


def _utc(times: npt.NDArray[np.datetime64]) -> list[dt.datetime]:
    found: list[dt.datetime] = pa.array(times.astype("datetime64[us]"),
                                        pa.timestamp("us", tz="UTC")).to_pylist()  # fmt: skip
    return found


def _slip(side: Side, price: float, basis: float | None) -> float | None:
    """5.7's `side·(fill_price/basis - 1)·1e4`: a buy above its basis is a cost."""
    if basis is None or not basis > 0:
        return None
    return (1 if side in _BUYING else -1) * (price / basis - 1) * 1e4


def _decision_of(ids: Sequence[str]) -> dict[dt.date, str]:
    """Each decision's id by its session date (`{sleeve}:{YYYYMMDD}:{clock}`, 5.1.3)."""
    return {dt.datetime.strptime(i.split(":")[1], "%Y%m%d").date(): i for i in ids}


def decisions_table(grid: DecisionGrid, snapshot_id: str, semantic_hash: str,
                    availability_policy: str | None) -> pa.Table:  # fmt: skip
    """5.1.3: the `DecisionContext` of every decision of the grid, whatever it selected, for
    the one sleeve of a backtest, its market. Each is on the schedule, and none has an anchor:
    the recursion is not built (T7.1). The table is a shareable file, so the calendar's name
    is masked as the manifest's is (5.9.3)."""
    calendar_id = masked_text(grid.calendar_id)
    contexts = [
        DecisionContext(
            decision_id=f"{grid.market}:{day:%Y%m%d}:{grid.clock}", snapshot_id=snapshot_id,
            snapshot_semantic_hash=semantic_hash, sleeve_id=grid.market,
            calendar_id=calendar_id, session_date=day, decision_ts=at, clock=grid.clock,
            availability_policy=availability_policy, scheduled=True, anchor_decision_id=None,
        )
        for day, at in zip(grid.session_dates, grid.decision_ts, strict=True)
    ]  # fmt: skip
    return pa.Table.from_pylist([dataclasses.asdict(c) for c in contexts], schema=DECISIONS)


def orders_table(result: SimResult, view: MarketView, calendar: Calendar, grid: DecisionGrid,
                 decision_ids: Sequence[str], initial: AccountState,
                 close_rule: str = "close") -> pa.Table:  # fmt: skip
    """The run's order events in the order they happened: by session, then phase, then as the
    loop made them; an order's `created` row is the last of its decision's phase, after the
    older orders it replaced were cancelled (5.6.3 (7))."""
    decided = _decision_of(decision_ids)
    decided_at = dict(zip(grid.session_dates, grid.decision_ts, strict=True))
    days = calendar.dates.astype("datetime64[D]").tolist()
    opens = dict(zip(days, _utc(calendar.ts_open), strict=True))
    closes = dict(zip(days, _utc(calendar.ts_close), strict=True))
    s = result.state
    made: dict[int, str] = {}  # each order's decision
    seen: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    before = len(initial.order_seq)
    for t, step in zip(result.sessions, result.steps, strict=True):
        day = view.calendar[t]
        events = list(step.events)
        new = range(before, len(step.state.order_seq))
        before = len(step.state.order_seq)
        if len(new):
            made |= dict.fromkeys(new, decided[day])
            asked = step.state.order_requested_qty.tolist()
            where = step.state.order_instrument_idx.tolist()
            listed = view.listing_session
            created = [(Phase.DECISION, OrderEvent(
                k, "created", None, 0, Status.NEW, quantities=(asked[k], 0, 0, asked[k]),
                new_listing=listed is not None and int(listed[where[k]]) == t))
                for k in new]  # fmt: skip
            last = max((n for n, (p, _) in enumerate(events) if p <= Phase.DECISION), default=-1)
            events[last + 1 : last + 1] = created
        for phase, event in events:
            if phase is Phase.DECISION:
                ts = decided_at[day]
            else:
                ts = opens[day] if phase in _AT_OPEN else closes[day]
            row: dict[str, Any] = {
                "event_kind": _KIND.get(event.kind, event.kind), "phase": phase.name.lower(),
                "ts_event": ts, "session_date": day, "currency": view.currency,
                "snapshot_id": view.snapshot_id, "reason": event.reason,
            }  # fmt: skip
            if row["event_kind"] not in _KINDS:
                raise AssertionError(f"an order event {event.kind!r} 5.9.1 does not list")
            if event.order_seq == NO_ORDER:  # #921 Decisions, 7: of no order
                row |= {"decision_id": decided[day]}
                if event.instrument_idx is not None:  # an intent of one name (5.9.1)
                    row[ID_COLUMN] = view.instruments[event.instrument_idx]
                key = decided[day]
            else:
                row |= _order(s, event, made[event.order_seq], view, t, phase, close_rule)
                key = str(row["order_id"])
            row["sleeve_id"] = str(row["decision_id"]).split(":")[0]
            row["event_id"] = _id(key, seen[key])
            seen[key] += 1
            rows.append(row)
    return pa.Table.from_pylist(rows, schema=ORDERS)


def _order(s: AccountState, event: OrderEvent, decision_id: str, view: MarketView,
           t: int, phase: Phase, close_rule: str) -> dict[str, Any]:  # fmt: skip
    """The cells of an event of order `event.order_seq`: the order's own, its quantities after
    the event, and a fill's record (5.6.4 "Fill record"), whose rule is its phase's, with the
    cost components the loop booked (5.6.8)."""
    k = event.order_seq
    i, side = int(s.order_instrument_idx[k]), Side(int(s.order_side[k]))
    kind, purpose = OrderType(int(s.order_type[k])), Purpose(int(s.order_purpose[k]))
    instrument = view.instruments[i]
    if kind is not OrderType.MARKET or purpose is not Purpose.REBALANCE:  # cells by event: T3.6
        raise NotImplementedError("the rows of limit, stop and exit orders: T3.6")
    if event.quantities is None:
        raise AssertionError(f"order {k}: an event {event.kind!r} without its quantities")
    requested, filled, cancelled, remaining = event.quantities
    decision_price = float(s.order_decision_price[k])
    cells: dict[str, Any] = {
        "order_id": _id(decision_id, instrument, purpose.name.lower(), k),
        "decision_id": decision_id, ID_COLUMN: instrument, "purpose": purpose.name.lower(),
        "order_type": kind.name.lower(), "side": side.name.lower(),
        "tif": Tif(int(s.order_tif[k])).name.lower(),  # a market order: no price, no trigger
        "requested_qty": requested, "filled_qty": filled, "cancelled_qty": cancelled,
        "remaining_qty": remaining, "status": Status(event.status).name,
        "decision_price": decision_price, "new_listing": event.new_listing,
    }  # fmt: skip
    if event.new_listing is None:  # an order's event is true or false, never null (5.6.5)
        raise AssertionError(f"order {k}: an event {event.kind!r} without new_listing")
    if event.kind != "fill":
        return cells
    opened = float(view.open_price[t - view.first, i])
    arrival = opened if opened > 0 else None  # the open O, null if absent (NaN is not > 0)
    paid = dict(event.costs)
    return cells | {
        "fill_qty": event.qty, "fill_price": event.price, "fill_value_minor": abs(event.cash_minor),
        **{column: paid.get(part, 0) for part, column in COST_COLUMNS.items()},
        "cost_unrounded": event.cost_unrounded, "fill_resolution": "1d",
        "fill_rule": {Phase.OPEN: "open", Phase.CLOSE_FILL: close_rule}[phase],
        "arrival_price": arrival,
        "slip_vs_decision_bps": _slip(side, event.price, decision_price),
        "slip_vs_arrival_bps": _slip(side, event.price, arrival),
    }  # fmt: skip


#: The kinds whose row moves cash (5.9.1's `cash_after_minor`): its amount, signed.
_CASH = frozenset(("funding", "fill_cash", "cost", "cash_in_lieu", "receivable_paid"))
#: 5.6.8's components and the `orders.parquet` columns that hold them (5.9.1).
COST_COLUMNS = {"commission": "commission_minor", "tax": "tax_minor",
                "spread": "spread_cost_minor", "impact": "impact_cost_minor",
                "other": "other_cost_minor", "bps": "bps_cost_minor"}  # fmt: skip


def account_events_table(orders: pa.Table, result: SimResult, view: MarketView,
                         calendar: Calendar, sleeve: str,
                         initial: AccountState) -> pa.Table:  # fmt: skip
    """The run's `account_events.parquet` (5.9.1), in the order booked: the starting cash as
    `funding` at the first session's start; then each session's start rows as the state kept
    them (`accounting._journal`), and its fills' cash, each in the chain of its fill's
    `event_id` in `orders`, in that table's order. `seq` counts the rows from 0 without a gap,
    from the run's last state, which a run resumed from a checkpoint ends with the same rows
    in (#921 Cases, 6; a saved run is not resumed yet)."""
    days = calendar.dates.astype("datetime64[D]").tolist()
    opens = dict(zip(days, _utc(calendar.ts_open), strict=True))
    s, scale = result.state, 10.0**view.minor_unit
    chains = s.journal_event_chain_id.to_pylist()
    known = _utc(s.journal_ts_known.astype("datetime64[us]"))  # -1 is read as no instant
    fills: dict[dt.date, list[dict[str, Any]]] = {}
    for r in orders.to_pylist():
        if r["event_kind"] == "fill":
            fills.setdefault(r["session_date"], []).append(r)
    first = view.calendar[result.sessions[0]] if result.sessions else None
    found: list[dict[str, Any]] = []
    if first is not None:
        found.append({"session_date": first, "phase": "session_start", "ts_event": opens[first],
                      "kind": "funding", "amount_minor": initial.cash_minor,
                      "amount_unrounded": float(initial.cash_minor)})  # fmt: skip
    for t in result.sessions:
        day = view.calendar[t]
        for n in np.flatnonzero(s.journal_session == t).tolist():
            found.append({
                "session_date": day, "phase": "session_start", "ts_event": opens[day],
                "kind": _journal.KINDS[s.journal_kind[n]], "event_chain_id": chains[n] or None,
                ID_COLUMN: view.instruments[s.journal_instrument_idx[n]],
                "amount_minor": int(s.journal_amount_minor[n]),
                "amount_unrounded": float(s.journal_amount_unrounded[n]),
                "qty_delta": int(s.journal_qty_delta[n]),
                "ts_known": known[n] if s.journal_ts_known[n] >= 0 else None,
            })  # fmt: skip
        for f in fills.get(day, []):
            sign = -1 if f["side"] in ("buy", "buy_to_cover") else 1
            found.append({
                "session_date": day, "phase": f["phase"], "ts_event": f["ts_event"],
                "kind": "fill_cash", "event_chain_id": f["event_id"], ID_COLUMN: f[ID_COLUMN],
                "amount_minor": sign * f["fill_value_minor"],
                "amount_unrounded": sign * f["fill_qty"] * f["fill_price"] * scale,
            })  # fmt: skip
            paid = sum(f[column] or 0 for column in COST_COLUMNS.values())  # null: 0, as daily's
            if paid:  # its cost: a row of the fill's chain, which feeds `costs` (5.9.1)
                unrounded = -(f["cost_unrounded"] or 0.0)
                found.append(found[-1] | {"kind": "cost", "amount_minor": -paid,
                                          "amount_unrounded": unrounded})  # fmt: skip
    cash = 0
    for seq, row in enumerate(found):
        moved = row["amount_minor"] if row["kind"] in _CASH else 0
        cash += moved
        # 5.9.1: an obligation's. A fill and its cost are none, though the preset's may leave
        # cash below 0.
        short = moved < 0 and cash < 0 and row["kind"] not in ("fill_cash", "cost")
        row |= {"event_id": _id(sleeve, seq), "seq": seq, "sleeve_id": sleeve,
                "currency": view.currency, "snapshot_id": view.snapshot_id,
                "cash_after_minor": cash, "shortfall": short,
                "qty_delta": row.get("qty_delta", 0)}  # fmt: skip
        if row["kind"] in _CASH and row.get("ts_known") is None:  # its amount: known as booked
            row["ts_known"] = row["ts_event"]
    return pa.Table.from_pylist(found, schema=ACCOUNT_EVENTS)
