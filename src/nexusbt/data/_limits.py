"""5.6.5's price-limit facts of one market as the session loop reads them (`PriceLimits`), from
a package's `tradability_daily` and `market_rules` and the market's rules pack (4.7). Nothing
here computes a limit: the loop does (`execution._step.limit_prices`)."""

from __future__ import annotations

import csv
import datetime as dt
from collections.abc import Mapping
from importlib.resources import files
from typing import Any

import numpy as np
import pyarrow as pa

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import PriceLimits

#: A `market_rules` or pack row of 5.6.5's `pct`: (group, valid from, valid to, ratio).
Ratio = tuple[str, dt.date, dt.date | None, float]
#: (instruments, sessions) of the cells with a bar and no limit by any source.
Unknown = tuple[int, int]


def _resource(name: str) -> list[dict[str, str]]:
    text = files("nexusbt.resources").joinpath(name).read_text(encoding="utf-8")
    return list(csv.DictReader(text.splitlines()))


def _cells(table: pa.Table, ids: tuple[str, ...], days: list[dt.date], column: str,
           empty: Any, dtype: Any) -> np.ndarray:  # fmt: skip
    """`table`'s `column` on the block's cells (sessions x `ids`), `empty` where the row, the
    column or the value is absent; a flag is 1 or 0, so that an absent one stays -1."""
    out = np.full((len(days), len(ids)), empty, dtype)
    if column not in table.column_names:
        return out
    where, row = {i: k for k, i in enumerate(ids)}, {d: k for k, d in enumerate(days)}
    for i, day, value in zip(table[ID].to_pylist(), table["session_date"].to_pylist(),
                             table[column].to_pylist(), strict=True):  # fmt: skip
        if value is not None and i in where and day in row:
            out[row[day], where[i]] = value
    return out


def ratio_rows(rules_table: pa.Table | None, market: str, pack: Mapping[str, Any]) -> list[Ratio]:
    """5.6.5's `pct` sources after `tradability_daily`, the later first in the order a cell
    takes them: the pack's `price_limits` table, then the package's `market_rules`
    `price_limit` rows of `market` (TDS 5.27), each of which covers the cells it names, so the
    pack fills only those it does not. A group is a price-policy group or `*`; a `valid_to`
    the file does not hold is none."""
    rows = [(r["market"], dt.date.fromisoformat(r["valid_from"]),
             dt.date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
             float(r["limit_ratio"]))
            for r in _resource(pack["price_limits"]["table"])]  # fmt: skip
    if rules_table is not None:
        rows += [(str(r["venue_group"]), r["valid_from"], r.get("valid_to"),
                  float(r["limit_ratio"]))
                 for r in rules_table.to_pylist() if r["rule_kind"] == "price_limit"
                 and r["market"] == market and r.get("limit_ratio") is not None]  # fmt: skip
    return rows


def groups(instruments: pa.Table | None, ids: tuple[str, ...], market: str,
           pack: Mapping[str, Any]) -> list[str | None]:  # fmt: skip
    """Each of `ids`' price-policy group, its `venue_mic` by the pack's venue table (4.7):
    None where it has none or the table does not name it."""
    venues: dict[str, Any] = {}
    if instruments is not None and "venue_mic" in instruments.column_names:
        venues = dict(zip(instruments[ID].to_pylist(), instruments["venue_mic"].to_pylist(),
                          strict=True))  # fmt: skip
    named = {r["venue_mic"]: r["market"] for r in _resource(pack["costs"]["table_market_groups"])
             if r["country"] == market}  # fmt: skip
    return [named.get(venues.get(i) or "") for i in ids]


def price_limits(daily: pa.Table | None, rules_table: pa.Table | None,
                 instruments: pa.Table | None, ids: tuple[str, ...], dates: np.ndarray,
                 present: np.ndarray, market: str,
                 pack: Mapping[str, Any]) -> tuple[PriceLimits | None, Unknown]:  # fmt: skip
    """The limit facts on the block's cells, one row per session, and (instruments, sessions)
    of the cells with a bar (`present`) that no source gives a limit, which fill without limit
    rules. `None, (0, 0)` for a pack without `price_limits`, and for a package without
    `tradability_daily` (`daily`), which blocks by `obs_status` alone (5.6.5). Each name's
    last valid raw close, the reference's fallback, is the runner's to give
    (`previous_close` is NaN here, #1086 Decisions)."""
    if daily is None or "price_limits" not in pack:
        return None, (0, 0)
    days = dates.astype("datetime64[D]").tolist()

    def cell(column: str, empty: Any = np.nan, dtype: Any = np.float64) -> np.ndarray:
        return _cells(daily, ids, days, column, empty, dtype)

    ratio, pack_ratio = cell("price_limit_ratio"), np.full((len(days), len(ids)), np.nan)
    rows = ratio_rows(rules_table, market, pack)
    for k, group in enumerate(groups(instruments, ids, market, pack)):
        for name, start, stop, value in rows if group is not None else ():
            if name in (group, "*"):
                pack_ratio[[start <= d and (stop is None or d < stop) for d in days], k] = value
    up, down = cell("up_limit_price"), cell("down_limit_price")
    free = cell("admin_status", "", object) == "liquidation_trading"
    limits = PriceLimits(up, down, ratio, cell("reference_price"), np.full(ratio.shape, np.nan),
                         pack_ratio, cell("locked_up", -1, np.int8),
                         cell("locked_down", -1, np.int8), free)  # fmt: skip
    no_pct = np.isnan(ratio) & np.isnan(pack_ratio)
    unknown = present & ~free & (np.isnan(up) | np.isnan(down)) & no_pct
    return limits, (int(unknown.any(axis=0).sum()), int(unknown.any(axis=1).sum()))
