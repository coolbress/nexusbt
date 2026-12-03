"""The account's rows as it books them (5.9.1 `account_events`, #921): one row an entry of a
session's start, in the order booked, kept in the state so that a checkpoint carries them and
a resumed run writes none twice. A fill's cash is its order event's, not a row here."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
import pyarrow as pa

from nexusbt.accounting._state import AccountState

#: 5.9.1's kinds that a session's start books, by their code in `journal_kind`.
KINDS = ("dividend_entitlement", "receivable_booked", "receivable_paid", "cash_in_lieu",
         "share_change", "terminal_entitlement")  # fmt: skip
#: The kinds whose amount is a line of the bridge, `distributions` (5.9.1's table).
DISTRIBUTIONS = frozenset(("dividend_entitlement", "cash_in_lieu", "terminal_entitlement"))


def note(state: AccountState, kind: str, chain: str, *, session: int, instrument_idx: int,
         amount_minor: int = 0, unrounded: float = 0.0, qty_delta: int = 0,
         ts_known: int = -1) -> tuple[AccountState, int]:  # fmt: skip
    """`state` with one more row, and the row's position. `chain`: the event's
    `event_chain_id`; of events applied as one (5.6.10), the smallest of theirs. `ts_known`
    -1: no instant (an amount not yet known, or none)."""
    cells = {"kind": KINDS.index(kind), "session": session, "instrument_idx": instrument_idx,
             "amount_minor": amount_minor, "amount_unrounded": unrounded,
             "qty_delta": qty_delta, "ts_known": ts_known}  # fmt: skip
    grown: dict[str, Any] = {f"journal_{k}": np.append(getattr(state, f"journal_{k}"),
                                       np.asarray(v, getattr(state, f"journal_{k}").dtype))
             for k, v in cells.items()}  # fmt: skip
    ids = state.journal_event_chain_id
    grown["journal_event_chain_id"] = pa.concat_arrays(
        [ids, pa.array([min(chain.split("+"))], ids.type)]
    )
    return dataclasses.replace(state, **grown), len(state.journal_kind)


def distributed(state: AccountState, since: int) -> int:
    """The amounts of the rows from position `since` on that `distributions` sums."""
    kinds = np.array([KINDS[k] in DISTRIBUTIONS for k in state.journal_kind[since:].tolist()],
                     np.bool_)  # fmt: skip
    return int(state.journal_amount_minor[since:][kinds].sum())
