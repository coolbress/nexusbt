"""5.6.8's statutory charges of one market as the session loop reads them: the `verified = true`
`tax` and `other` rows of 4.7's cost table, in bp, on the block's cells (#841, ADR 0057). A row
that is not verified is not read, so it books nothing (#1085 Decisions, 5)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

from nexusbt.contracts import STATUTORY
from nexusbt.data._limits import _resource, groups

#: 4.7's cost table, the one `[costs] table = "default"` names.
TABLE = "costs/default_v1.csv"
F64 = npt.NDArray[np.float64]


def statutory_bps(instruments: pa.Table | None, ids: tuple[str, ...], dates: np.ndarray,
                  market: str, pack: Mapping[str, Any],
                  rows: list[dict[str, str]] | None = None) -> F64 | None:  # fmt: skip
    """(sessions, `ids`, `STATUTORY`): each verified row of `market` adds its bp where its
    side and component are the column's, its `market` is the instrument's price group or `*`,
    and the session is in `[valid_from, valid_to)` (an empty `valid_to`: no end). `None` where
    no verified row of `market` covers any of `dates`. `rows`: the table's, the shipped one's
    where not given."""
    rows = [r for r in (_resource(TABLE) if rows is None else rows)
            if r["country"] == market and r["verified"] == "true"
            and (r["side"], r["component"]) in STATUTORY]  # fmt: skip
    if not rows:  # no group to read: a pack without a venue table reads none
        return None
    days = dates.astype("datetime64[D]").tolist()
    group = groups(instruments, ids, market, pack)
    out = np.zeros((len(days), len(ids), len(STATUTORY)))
    for r in rows:
        since = dt.date.fromisoformat(r["valid_from"])
        until = dt.date.fromisoformat(r["valid_to"]) if r["valid_to"] else None
        on = [since <= d and (until is None or d < until) for d in days]
        mine = [r["market"] in ("*", g) for g in group]
        col = STATUTORY.index((r["side"], r["component"]))
        out[np.ix_(on, mine, [col])] += float(r["bps"])
    return out if out.any() else None
