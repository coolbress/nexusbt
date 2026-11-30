"""A delisting at a session's start (spec 5.6.13, 5.6.3 (1)(d)), and the E18 of the thin run
for what T3.11 builds: a held exit that was not observed, and a held cash merger (5.6.12)."""

from __future__ import annotations

import bisect
from collections.abc import Mapping
from typing import Any

from nexusbt.accounting._state import AccountState
from nexusbt.contracts import ID_COLUMN, CapabilityError, SessionInputs


def leaving(inputs: SessionInputs) -> list[tuple[int, Mapping[str, Any]]]:
    """The delisting rows whose terminal session x is this one, each with its instrument's
    position in the market block: x is the first session on or after `exit_date` (5.6.13).
    A row of an instrument outside the block is passed over."""
    if not inputs.delistings:
        return []
    if not inputs.calendar:
        raise AssertionError("a delisting row without the market's calendar")
    return [(inputs.instruments.index(row[ID_COLUMN]), row) for row in inputs.delistings
            if bisect.bisect_left(inputs.calendar, row["exit_date"]) == inputs.session
            and row[ID_COLUMN] in inputs.instruments]  # fmt: skip


def not_built(inputs: SessionInputs, table: str, event: str, instrument_id: str, what: str,
              why: str, clause: str) -> CapabilityError:  # fmt: skip
    """M1b's E18 for what T3.11 builds on a held name, `event` a row or a chain of `table`."""
    day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
    return CapabilityError(
        what=f"{what} is not built yet",
        where=f"{table}, on {event} of {instrument_id}, read at the session of {day}",
        why=why,
        fix=f"end the run before {day}",
        more=f"spec {clause} and 6.6 E18; ticket T3.11",
        layer=f"config — {table} {event}",
    )


def stop_held(state: AccountState, inputs: SessionInputs) -> None:
    """Stops where a name held at the start of its terminal session leaves: E18 where its exit
    value was not observed, `estimated` or `unobserved` under every `[delisting] policy`
    (#916 Decisions, 1). No holding is removed and no order cancelled yet, so one of a name
    not held that still has quantity to fill stops too: it would fill as the name leaves."""
    for i, row in leaving(inputs):
        held = int(state.qty[i])
        if held == 0:
            if state.order_remaining_qty[state.order_instrument_idx == i].any():
                raise NotImplementedError("a delisting's CANCELLED(delisted) of a live order")
            continue
        if held < 0:
            raise NotImplementedError("a delisting of a short holding: 5.6.13's obligation")
        if row.get("handled_by_event_id") is not None:  # TDS 5.13: no terminal value then
            raise NotImplementedError("a held delisting that a corporate action handles: T3.11")
        status = row["exit_value_status"]
        if status == "observed":
            raise NotImplementedError("a held delisting's terminal entitlement: 5.6.13")
        raise not_built(
            inputs, "delistings", f"delisting {row['delisting_id']}", inputs.instruments[i],
            f"a held delisting whose exit value is {status}",
            "5.6.13 values it by [delisting] policy, and going on would keep the holding at its"
            " last price", "5.6.13")  # fmt: skip
