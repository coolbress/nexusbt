"""The account's rows as it books them (5.9.1 `account_events`, #921): one row an entry of a
session's start, in the order booked, kept in the state so that a checkpoint carries them and
a resumed run writes none twice. A fill's cash is its order event's, not a row here."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
import pyarrow as pa

from nexusbt.accounting._state import AccountState

#: 5.9.1's kinds that a session's start books, by their code in `journal_kind`; a new kind
#: goes at the end, so that a code keeps its kind.
KINDS = ("dividend_entitlement", "receivable_booked", "receivable_paid", "cash_in_lieu",
         "share_change", "terminal_entitlement", "dividend_tax", "action_correction")  # fmt: skip
#: The kinds whose amount is a line of the bridge, by that line (5.9.1's table).
LINES = {**dict.fromkeys(("dividend_entitlement", "cash_in_lieu", "terminal_entitlement"),
                         "distributions"),
         "dividend_tax": "taxes", "action_correction": "action_corrections"}  # fmt: skip


def note(state: AccountState, kind: str, chain: str, *, session: int, instrument_idx: int,
         amount_minor: int = 0, unrounded: float = 0.0, qty_delta: int = 0,
         ts_known: int = -1) -> tuple[AccountState, int]:  # fmt: skip
    """`state` with one more row, and the row's position. `chain`: the event's
    `event_chain_id` (of events applied as one, `Due.first`). `ts_known`
    -1: no instant (an amount not yet known, or none)."""
    cells = {"kind": KINDS.index(kind), "session": session, "instrument_idx": instrument_idx,
             "amount_minor": amount_minor, "amount_unrounded": unrounded,
             "qty_delta": qty_delta, "ts_known": ts_known}  # fmt: skip
    grown: dict[str, Any] = {f"journal_{k}": np.append(getattr(state, f"journal_{k}"),
                                       np.asarray(v, getattr(state, f"journal_{k}").dtype))
             for k, v in cells.items()}  # fmt: skip
    ids = state.journal_event_chain_id
    grown["journal_event_chain_id"] = pa.concat_arrays([ids, pa.array([chain], ids.type)])
    return dataclasses.replace(state, **grown), len(state.journal_kind)


def lines(state: AccountState, since: int) -> dict[str, int]:
    """The amounts of the rows from position `since` on, summed by the bridge line each
    feeds; a line no row feeds is left out."""
    found: dict[str, int] = {}
    for kind, amount in zip(state.journal_kind[since:].tolist(),
                            state.journal_amount_minor[since:].tolist(), strict=True):  # fmt: skip
        if (line := LINES.get(KINDS[kind])) is not None:
            found[line] = found.get(line, 0) + amount
    return found
