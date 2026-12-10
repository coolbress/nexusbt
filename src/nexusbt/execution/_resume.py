"""A checkpoint at a phase boundary and the resume from it (spec 5.6.1, INV-10; #918 Decisions,
8): the state's arrays and the meta JSON as `accounting._checkpoint` writes them, and a second
Arrow IPC table with the session's order events and ledger entries so far, empty where the cut
is at `session_end`."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Sequence
from typing import Any

import pyarrow as pa

from nexusbt.accounting import Event
from nexusbt.accounting._checkpoint import dump, load
from nexusbt.contracts import Phase
from nexusbt.execution._loop import Partial
from nexusbt.execution._orders import OrderEvent, Status

#: The session table: one row an order event (`record` "event") or a ledger entry ("entry").
SESSION = pa.schema([
    ("record", pa.string()), ("phase", pa.int8()), ("order_seq", pa.int64()),
    ("kind", pa.string()), ("reason", pa.string()), ("qty", pa.int64()), ("status", pa.int8()),
    ("price", pa.float64()), ("cash_minor", pa.int64()), ("amount_minor", pa.int64()),
    *((f"{k}_qty", pa.int64()) for k in ("requested", "filled", "cancelled", "remaining")),
    ("instrument_idx", pa.int64()),  # a decision's event of no order, of one name (5.6.7)
])  # fmt: skip
_QTY = ("requested_qty", "filled_qty", "cancelled_qty", "remaining_qty")


def _ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_file(sink, table.schema) as writer:  # uncompressed, as 5.6.1's
        writer.write_table(table)
    data: bytes = sink.getvalue().to_pybytes()
    return data


def cut(partial: Partial, day: dt.date, snapshot_ids: Sequence[str]) -> tuple[bytes, bytes, str]:
    """The checkpoint after `partial.done` of the session of `day`: the state's IPC file, the
    session table's and the meta JSON."""
    if partial.done is None:
        raise AssertionError("a checkpoint is cut after a phase")
    state, meta = dump(partial.state, session=day, phase=partial.done, snapshot_ids=snapshot_ids)
    rows: list[dict[str, object]] = []
    if partial.done is not Phase.SESSION_END:  # the session's end has settled them
        for p, e in partial.events:
            rows.append({"record": "event", "phase": int(p), "order_seq": e.order_seq,
                         "kind": e.kind, "reason": e.reason, "qty": e.qty,
                         "status": int(e.status), "price": e.price, "cash_minor": e.cash_minor,
                         "amount_minor": 0, "instrument_idx": e.instrument_idx}
                        | dict(zip(_QTY, e.quantities or (None,) * 4, strict=True)))  # fmt: skip
        for entry in partial.entries:
            rows.append({"record": "entry", "kind": entry.kind,
                         "amount_minor": entry.amount_minor})  # fmt: skip
    return state, _ipc(pa.Table.from_pylist(rows, schema=SESSION)), meta


def _quantities(row: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """An event's four quantities after it, as `cut` wrote them; none for a decision's."""
    if row["requested_qty"] is None:
        return None
    requested, filled, cancelled, remaining = (int(row[k]) for k in _QTY)
    return requested, filled, cancelled, remaining


def restore(state: bytes, session: bytes, meta: str) -> Partial:
    """The session as it was cut: its state, the phase it was cut after, its events and entries
    so far. A cut at `session_end` gives `Partial(state)`, the next session not yet started:
    the one cut was finished before it."""
    done = Phase[json.loads(meta)["phase"].upper()]
    if done is Phase.SESSION_END:
        return Partial(load(state))
    rows = pa.ipc.open_file(session).read_all().to_pylist()
    events = tuple((Phase(r["phase"]), OrderEvent(r["order_seq"], r["kind"], r["reason"],
                                                  r["qty"], Status(r["status"]), r["price"],
                                                  r["cash_minor"], _quantities(r),
                                                  instrument_idx=r.get("instrument_idx")))
                   for r in rows if r["record"] == "event")  # fmt: skip
    entries = tuple(Event(r["kind"], r["amount_minor"]) for r in rows if r["record"] == "entry")
    return Partial(load(state), done, events, entries)
