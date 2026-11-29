"""A sleeve's state as a checkpoint (spec 5.6.1): the state's arrays as uncompressed Arrow IPC,
and a meta JSON beside them. No pickle (2.6). Where the two are kept is the book store's (5.9.6).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from collections.abc import Sequence
from typing import Any

import numpy as np
import pyarrow as pa

from nexusbt.accounting._state import AccountState
from nexusbt.contracts import CHECKPOINT_SCHEMA, Phase


def dump(
    state: AccountState, *, session: dt.date, phase: Phase, snapshot_ids: Sequence[str]
) -> tuple[bytes, str]:
    """The IPC file's bytes and the meta JSON: the schema, the last processed session and
    phase, the snapshot ids and `state_version`. The file is one row: an array of the state is
    a list cell, a scalar a plain cell, each under its field's name."""
    columns: dict[str, pa.Array] = {}
    for field in dataclasses.fields(state):
        cell = getattr(state, field.name)
        if isinstance(cell, np.ndarray | pa.Array):
            columns[field.name] = pa.ListArray.from_arrays([0, len(cell)], pa.array(cell))
        else:
            columns[field.name] = pa.array([cell])
    table = pa.table(columns)
    sink = pa.BufferOutputStream()
    with pa.ipc.new_file(sink, table.schema) as writer:  # no compression unless asked
        writer.write_table(table)
    meta = {"schema": CHECKPOINT_SCHEMA, "session": session.isoformat(),
            "phase": phase.name.lower(), "snapshot_ids": list(snapshot_ids),
            "state_version": state.state_version}  # fmt: skip
    return sink.getvalue().to_pybytes(), json.dumps(meta, sort_keys=True)


def load(ipc: bytes) -> AccountState:
    """The state `dump` wrote, cell for cell, with each array's type as it was."""
    table = pa.ipc.open_file(ipc).read_all()

    def cell(name: str) -> Any:
        column = table.column(name).combine_chunks()
        if not pa.types.is_list(column.type):
            return column[0].as_py()
        values = column.values
        if not pa.types.is_primitive(values.type):  # the ids: an Arrow array of strings
            return values
        return np.array(values.to_numpy(zero_copy_only=False))  # its own cells, writable

    return AccountState(**{name: cell(name) for name in table.column_names})
