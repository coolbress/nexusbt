"""`Snapshot.actions(market, cutoff)` (spec 5.3.3a): one market's corporate actions through the
one resolver, `nexusbt_tds.actions.resolve`; the engine resolves nothing itself."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import ResolvedActions, SnapshotError
from nexusbt.data._datasets import dataset
from nexusbt_tds.actions import CASH_DISTRIBUTIONS, resolve

if TYPE_CHECKING:
    from nexusbt_tds.manifest import Manifest


class ActionRows:
    """The rows of one package's `corporate_actions`, per market, read from the files once
    and kept (#621): a package's files do not change after it is opened, so each cutoff
    resolves the same rows it would have read again."""

    def __init__(self, manifest: Manifest) -> None:
        self._manifest = manifest
        self._tables: tuple[pa.Table, pa.Table] | Literal[False] | None = False  # False: unread
        self._by_market: dict[str, pa.Table] = {}

    def of(self, market: str) -> pa.Table | None:
        """`market`'s events with the package's pay-date declaration applied (analysis);
        None where the package has no `corporate_actions` or no `instruments`."""
        if self._tables is False:
            events = _rows(self._manifest, dataset(self._manifest.data, "corporate_actions"))
            instruments = _rows(self._manifest, dataset(self._manifest.data, "instruments"))
            self._tables = None if events is None or instruments is None else (events, instruments)
        if self._tables is None:
            return None
        if market not in self._by_market:
            events, instruments = self._tables
            ids = instruments.filter(pc.equal(instruments["market"], market))[ID]
            self._by_market[market] = with_declared_pay_dates(
                self._manifest, events.filter(pc.is_in(events[ID], ids)), analysis=True
            )
        return self._by_market[market]


def resolved_actions(rows: ActionRows, market: str, cutoff: object) -> ResolvedActions:
    """The chains of `market`'s instruments at `cutoff`: an aware datetime, a numpy
    `datetime64` in UTC (as `Calendar.ready`), or None for the whole package (+inf)."""
    mine = rows.of(market)
    if mine is None:
        return ResolvedActions({})
    return ResolvedActions(resolve(mine, _at(cutoff)).chains)


def with_declared_pay_dates(manifest: Manifest, events: pa.Table, *,
                            analysis: bool = False) -> pa.Table:  # fmt: skip
    """`events`, rows of the package's `corporate_actions`, with its declaration applied. For
    `analysis`, a declaration the engine cannot read leaves the rows as they are: 5.6.11 does
    not block analysis on the pay date, and a backtest has stopped on it before it began
    (`check_pay_dates`)."""
    try:
        return declared_pay_dates(events, declaration(manifest),
                                  str(manifest.data["snapshot_id"]))  # fmt: skip
    except SnapshotError:
        if analysis:
            return events
        raise


def declaration(manifest: Manifest) -> object:
    """The package's `pay_date_when_missing`, in the params of `corporate_actions`; None
    where it declares none."""
    params = (dataset(manifest.data, "corporate_actions") or {}).get("params") or {}
    return params.get("pay_date_when_missing")


def declared_pay_dates(events: pa.Table, declaration: object, snapshot_id: str) -> pa.Table:
    """5.6.11, TDS 5.11: each cash distribution row without a `pay_date`, the date the
    package's `pay_date_when_missing` declaration gives, its ex-date or a number of calendar
    days after it, with `pay_date_status = declared`; the other rows as they are. No
    declaration: the rows as they are, a backtest having stopped before it began
    (`check_pay_dates`). A declaration of neither form is E14."""
    if declaration is None:
        return events
    days = declared_days(declaration, snapshot_id)
    rows = events.to_pylist()
    for row in rows:
        if row["kind"] in CASH_DISTRIBUTIONS and row.get("pay_date") is None:
            try:
                row["pay_date"] = row["ex_date"] + dt.timedelta(days=days)
            except OverflowError:  # past the year 9999: no date to pay on
                raise _unread(declaration, snapshot_id) from None
            row["pay_date_status"] = "declared"
    schema = events.schema
    for name, kind in (("pay_date", pa.date32()), ("pay_date_status", pa.string())):
        if name not in schema.names:  # an optional column the package left out
            schema = schema.append(pa.field(name, kind))
        elif pa.types.is_null(schema.field(name).type):  # all null: no type was written
            schema = schema.set(schema.get_field_index(name), pa.field(name, kind))
    return pa.Table.from_pylist(rows, schema=schema)


def declared_days(declaration: object, snapshot_id: str) -> int:
    """The calendar days after the ex-date that `pay_date_when_missing` declares."""
    if declaration == {"rule": "ex_date"}:
        return 0
    if isinstance(declaration, dict) and declaration.keys() == {"calendar_days"}:
        days = declaration["calendar_days"]
        if isinstance(days, int) and not isinstance(days, bool) and days >= 0:
            return days
    raise _unread(declaration, snapshot_id)


def _unread(declaration: object, snapshot_id: str) -> SnapshotError:
    """E14 of a declaration the engine cannot read (#1083 Decision 4)."""
    return SnapshotError(
        what=f"pay_date_when_missing {json.dumps(declaration)} is not a declaration the engine"
        " reads",
        where="params of dataset corporate_actions",
        why="a dividend's cash arrives on its ex-date or a number of calendar days after it"
            " (5.6.11)",
        fix='declare {"rule": "ex_date"} or {"calendar_days": N}, N a whole number of 0 or more',
        more="spec 5.6.11 and TDS 5.11",
        layer=f"data — snapshot {snapshot_id} / corporate_actions / pay_date / producer -",
    )  # fmt: skip


def _rows(manifest: Manifest, entry: Mapping[str, Any] | None) -> pa.Table | None:
    tables = [pq.read_table(manifest.root / f["path"]) for f in (entry or {}).get("files", [])]
    return pa.concat_tables(tables, promote_options="default") if tables else None


def _at(cutoff: object) -> dt.datetime | None:
    if cutoff is None:
        return None
    if isinstance(cutoff, np.datetime64):
        naive: dt.datetime = cutoff.astype("datetime64[us]").item()
        return naive.replace(tzinfo=dt.UTC)
    if isinstance(cutoff, dt.datetime) and cutoff.tzinfo is not None:
        return cutoff
    raise TypeError(f"a cutoff is an aware datetime, a UTC datetime64 or None, not {cutoff!r}")
