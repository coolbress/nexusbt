"""A market's dense block of daily bars (spec 5.3.1, 4.6), T1.4 (#236)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import SnapshotError
from nexusbt.data._calendar import bars_availability
from nexusbt.data._datasets import needed

if TYPE_CHECKING:
    from numpy.typing import NDArray

    from nexusbt.data._calendar import Calendar
    from nexusbt_tds.manifest import Manifest

#: `obs_status` codes of a block's cells, by position: TDS 5.5's four; `unstated`, a bar whose
#: `obs_status` is null (no state given, its values read as stored; #725 Decisions 129); and
#: -1, the last, no bar.
OBS_STATUS = np.array(["traded", "no_trade", "halted", "missing", "unstated", "absent"])
_STATES = pa.array(OBS_STATUS[:4])  # the values TDS 5.5 gives `obs_status`
_UNSTATED = 4
#: The `Price` columns 3.2 derives from a bars column: the block holds that column as stored,
#: and the executor adjusts a window by the column's basis (5.3.3), `close_tr`'s with C_total.
_SOURCE = {"close_tr": "close", "close_unadjusted": "close", "volume_unadjusted": "volume"}
#: Price cells NaN in a halted or missing session (3.2); `no_trade` keeps its reference close.
_BAR_PRICES = frozenset({"open", "high", "low", "close"})  # the columns 4.4 reads as no price
_PRICES = frozenset({"open", "high", "low", "close", "close_tr", "close_unadjusted"})
_VOLUMES = ("volume", "volume_unadjusted")  # 0 in a `no_trade` session (3.2)
#: `open`, `high`, `low`, `volume` and `value_traded` without a value are E14 or E18 at open,
#: never a fallback (4.4-3; F-01 and F-18 retired, #705).
OHL = ("open", "high", "low")
_INTEGER = frozenset({"i8", "i16", "i32", "i64"})
#: Columns a bars file may lack: the block reads them when present (TDS 5.5).
_OPTIONAL = ("obs_status", "ts_end", "ts_available")
#: The ends of the first and the last block's span: bars before or after the calendar.
_FIRST, _LAST = np.datetime64("0001-01-01", "D"), np.datetime64("9999-12-31", "D")


@dataclass(frozen=True, slots=True, eq=False)
class MarketBlock:
    """Rows = sessions, columns = the market's equity, non-synthetic instruments listed in the
    chunk (5.3.1). Every array is `(rows, columns)`: `values[field]` float64, `exists` the
    listing mask, `obs_status` codes into `OBS_STATUS`, `ts_available` each cell's availability
    instant (NaT without a bar), which a reader compares with `ready(t)` (5.1.2); a late bar
    stays in its session's row. The first `overlap` rows are the previous chunk's tail.
    `dropped` names each bar the read left out for a cause no other rule gives, as
    `(dataset, cause, file, row)`: `unknown_instrument`, an `instrument_id` that `instruments`
    lacks, and `not_a_session`, a column's bar on a day that is no session of the calendar;
    a bar is named by a block whose span holds its date and that opens its file, the span
    running between the sessions next to the block's first and last rows, open at the
    calendar's ends; the days between two blocks are in both spans, so each day's file is
    opened by one of them (4.4, INV-12; #866)."""

    market: str
    dates: NDArray[np.datetime64]
    overlap: int
    instrument_ids: tuple[str, ...]
    values: Mapping[str, NDArray[np.float64]]
    exists: NDArray[np.bool_]
    obs_status: NDArray[np.int8]
    ts_available: NDArray[np.datetime64]
    dropped: frozenset[tuple[str, str, str, int]] = frozenset()
    #: Each column's last price session, NaT while listed (TDS 5.1); None: not given. A
    #: universe ends there (3.6); `exists` runs to `delisted_on`.
    last_session: NDArray[np.datetime64] | None = None
    #: Each bar the read found with a price of 0 or below in a column it reads, as
    #: `(dataset, cause, file, row)` with the cause `price_zero` or `price_negative`; the prices
    #: are read as no price (4.4, #874). The run counts them, apart from `dropped`.
    no_price: frozenset[tuple[str, str, str, int]] = frozenset()


def partition_values(path: str, partitioning: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A file's partition values, read from its path (4.6; they are not in the file): integer
    types as `int`, every other value as its text."""
    types = {p.get("name"): p.get("type") for p in partitioning}
    parts = dict(p.split("=", 1) for p in Path(path).parent.parts if "=" in p)
    return {k: int(v) if types.get(k) in _INTEGER else v for k, v in parts.items()}


def build_block(
    manifest: Manifest, calendar: Calendar, fields: Sequence[str], sessions: object, overlap: int
) -> MarketBlock:
    """The block of `fields` over the calendar rows from the first to the last of `sessions`,
    after up to `overlap` rows before them, the previous chunk's tail (5.3.1). The columns
    are the instruments listed in `sessions`; the overlap rows show those columns."""
    given = np.asarray(sessions, dtype="datetime64[D]")
    ends = np.searchsorted(calendar.dates, given[[0, -1]]) if len(given) else (-1, -1)
    first, last = (int(e) for e in ends)
    if not 0 <= first <= last < len(calendar.dates) or (
        (calendar.dates[[first, last]] != given[[0, -1]]).any()
    ):
        raise ValueError(f"sessions {given[:1]}..{given[-1:]} are not {calendar.market} sessions")
    if overlap < 0:
        raise ValueError(f"overlap {overlap} is negative; it counts rows before the sessions")
    start = max(0, first - overlap)
    dates = calendar.dates[start : last + 1]
    bars = needed(manifest.data, "bars")  # by kind and freq=1d, never by list order (4.3)
    instruments = needed(manifest.data, "instruments")
    ids, listed, delisted, known, ended = _axis(manifest, instruments, calendar.market, given)
    n, shape = len(ids), (len(dates), len(ids))
    exists = (listed[None, :] <= dates[:, None]) & ~(delisted[None, :] < dates[:, None])
    values = {f: np.full(shape, np.nan) for f in fields}
    status = np.full(shape, -1, dtype=np.int8)
    available = np.full(shape, np.datetime64("NaT", "us"))
    source, _ = bars_availability(bars, str(manifest.data["snapshot_id"]))
    sources = [_SOURCE.get(f, f) for f in fields]
    wanted = [ID, "session_date", "close", *sources]
    optional = [*_OPTIONAL, *([source] if source != "ts_close" else [])]  # ts_close: calendar's
    span = (calendar.dates[start - 1] if start else _FIRST,
            calendar.dates[last + 1] if last + 1 < len(calendar.dates) else _LAST)  # fmt: skip
    dropped: set[tuple[str, str, str, int]] = set()
    no_price: set[tuple[str, str, str, int]] = set()
    # A chunk with no listed instrument opens its files too: a bar of an unknown instrument
    # dated in its span is named only by a block that opens that bar's file (#888).
    for path in _files(bars, calendar.market, dates):
        try:
            meta = pq.read_metadata(manifest.root / path)
            drops = (known, calendar.dates, span)
            rows, cols, table, left, kept = _cells(manifest.root / path, meta, ids, dates,
                                                   wanted, optional, drops)  # fmt: skip
        except OSError as failed:  # a file that went away after the open (G-132)
            raise _unreadable(manifest, bars, path, failed) from failed
        dropped |= {(str(bars["name"]), cause, path, int(i)) for cause, at in left for i in at}
        if not n:  # no cell to fill
            continue
        if source not in (*table.column_names, "ts_end", "ts_close"):
            raise _absent(manifest, bars, path, source)
        seen = np.zeros(len(rows), np.bool_)  # a bar with a price that is not positive
        worst = np.zeros(len(rows))  # the lowest such price of each bar
        for f, s in zip(fields, sources, strict=True):
            if s in table.column_names:
                cells = table[s].to_numpy(zero_copy_only=False).astype(np.float64)
                if s in _BAR_PRICES:  # 0 or below is no price, not a stop (4.4, #874)
                    with np.errstate(invalid="ignore"):
                        bad = cells <= 0
                    seen |= bad
                    worst = np.minimum(worst, np.where(bad, cells, 0.0))
                    cells = np.where(bad, np.nan, cells)
                values[f][rows, cols] = cells
        no_price |= {(str(bars["name"]), "price_negative" if worst[i] < 0 else "price_zero",
                      path, int(kept[i])) for i in np.flatnonzero(seen)}  # fmt: skip
        if "obs_status" in table.column_names:  # a null one states nothing: values as stored
            given = table["obs_status"]  # a value outside 5.5's four (S006) is hidden, as before
            codes = pc.if_else(pc.is_null(given), _UNSTATED, pc.index_in(given, _STATES))
            status[rows, cols] = codes.fill_null(-1).to_numpy().astype(np.int8)
        else:  # no column: no row states one, as a null (3.2; F-03 retired, #705)
            status[rows, cols] = _UNSTATED
        available[rows, cols] = _available(source, table, calendar, start + rows)
    status[exists & (status == -1)] = 3  # a listed session without a row: missing (TDS 5.5)
    hidden = (status == 2) | (status == 3)  # halted, missing
    for f in fields:
        values[f][hidden & (f in _PRICES)] = np.nan
        values[f][~exists] = np.nan
    for f in (f for f in _VOLUMES if f in values):
        values[f][status == 1] = 0.0  # no_trade (3.2)
    status[~exists] = -1
    return MarketBlock(calendar.market, dates, first - start, ids, values, exists, status,
                       available, frozenset(dropped), ended, frozenset(no_price))  # fmt: skip


def _files(entry: Mapping[str, Any], market: str, dates: NDArray[np.datetime64]) -> list[str]:
    """The bars files that can hold rows of `market` on `dates`, chosen by the path's partition
    values and `files[].stats` alone, no footer opened (4.6, P1). The statistics are read as
    dates; a value that is no date leaves the file to be read (#480)."""
    low, high = dates[0].item(), dates[-1].item()
    chosen = []
    for f in entry["files"]:
        parts = partition_values(f["path"], entry.get("partitioning", []))
        if parts.get("market", market) != market:
            continue
        if "year" in parts and not low.year <= int(parts["year"]) <= high.year:
            continue
        span = (f.get("stats") or {}).get("session_date")
        first, last = _dates(span) if isinstance(span, list) and len(span) == 2 else (None,) * 2
        if (last is not None and last < low) or (first is not None and first > high):
            continue
        chosen.append(f["path"])
    return chosen


def _dates(span: Sequence[object]) -> tuple[dt.date | None, dt.date | None]:
    """A statistic's first and last dates (4.6): `YYYY-MM-DD` or ISO 8601 date-time text gives
    its date, widened by a day on its side when it carries a UTC offset, since the market's
    date may be another; a value that is no date gives None."""
    out: list[dt.date | None] = []
    for value, side in zip(span, (-1, 1), strict=True):
        try:
            stamp = dt.datetime.fromisoformat(str(value))
        except ValueError:
            out.append(None)
            continue
        out.append(stamp.date() + dt.timedelta(days=side if stamp.tzinfo else 0))
    return out[0], out[1]


def block_columns(manifest: Manifest, market: str, sessions: object) -> tuple[str, ...]:
    """The columns `build_block` gives over `sessions`, read from `instruments` alone."""
    given = np.asarray(sessions, dtype="datetime64[D]")
    return _axis(manifest, needed(manifest.data, "instruments"), market, given)[0]


def _axis(
    manifest: Manifest, entry: Mapping[str, Any], market: str, given: NDArray[np.datetime64]
) -> tuple[tuple[str, ...], NDArray[np.datetime64], NDArray[np.datetime64], NDArray[Any],
           NDArray[np.datetime64]]:  # fmt: skip
    """The block's columns: `equity ∧ not synthetic` of `market` whose listing period
    `[listed_on, delisted_on]` meets the chunk's own sessions, by `instrument_id` (5.3.1);
    then every `instrument_id` of `instruments`, of any market, and the columns'
    `last_session` (NaT where null, or with no such column)."""
    tables = [pq.read_table(manifest.root / f["path"]) for f in entry["files"]]
    t = pa.concat_tables(tables)
    known = np.array(t[ID].to_pylist(), dtype=object)
    keep = pc.and_(pc.equal(t["market"], market), pc.equal(t["asset_class"], "equity"))
    keep = pc.and_(keep, pc.invert(pc.fill_null(t["is_synthetic"], False)))
    t = t.filter(keep).sort_by(ID)
    listed = t["listed_on"].to_numpy(zero_copy_only=False).astype("datetime64[D]")
    # nullable, so a package may leave the column out of every file (TDS 4.5): none delisted
    delisted, ended = (
        t[name].to_numpy(zero_copy_only=False).astype("datetime64[D]")
        if name in t.column_names
        else np.full(len(t), np.datetime64("NaT", "D"))  # a unit: NumPy 2
        for name in ("delisted_on", "last_session")
    )
    meets = (listed <= given[-1]) & ~(delisted < given[0])
    ids = tuple(str(i) for i in np.array(t[ID].to_pylist(), dtype=object)[meets])
    return ids, listed[meets], delisted[meets], known, ended[meets]


def listed_at(
    manifest: Manifest, market: str, sessions: NDArray[np.datetime64]
) -> tuple[tuple[str, ...], NDArray[np.bool_]]:
    """The instruments `market` lists in `sessions` (ascending), and per session and instrument
    whether it is listed then (3.6: `listed_on <= session <= last_session`; `delisted_on` ends
    the listing as it ends a block's columns). No bar is read."""
    given = np.asarray(sessions, dtype="datetime64[D]")
    ids, listed, delisted, _, ended = _axis(
        manifest, needed(manifest.data, "instruments"), market, given
    )
    day = given[:, None]
    return ids, (listed[None, :] <= day) & ~(delisted[None, :] < day) & ~(ended[None, :] < day)


def _unreadable(
    manifest: Manifest, bars: Mapping[str, Any], path: str, failed: OSError
) -> SnapshotError:
    """E14 `TDS-M004` (5.9.1, G-132): a listed file that cannot be read after the run began.
    The run is aborted, not sealed, and nothing read before the failure is used."""
    data, producer = manifest.data, manifest.data.get("producer")
    said = (
        "listed file is missing"
        if isinstance(failed, FileNotFoundError)
        else (f"listed file cannot be read ({type(failed).__name__})")
    )
    return SnapshotError.from_check(
        path=str(manifest.root), counts={"TDS-M004": 1}, dataset=str(bars["name"]), file=path,
        key="-", hint=said, snapshot_id=str(data["snapshot_id"]),
        producer=str(producer.get("name", "-")) if isinstance(producer, dict) else "-",
    )  # fmt: skip


def _absent(manifest: Manifest, bars: Mapping[str, Any], path: str, column: str) -> SnapshotError:
    """E14 `TDS-T002` (#480): the column rule names a column the file lacks, which the checker
    finds at `schema` and `manifest` leaves unread (TDS 6.2)."""
    data, producer = manifest.data, manifest.data.get("producer")
    return SnapshotError.from_check(
        path=str(manifest.root), counts={"TDS-T002": 1}, dataset=str(bars["name"]), file=path,
        key="-", hint=f"availability names column {column}, which the file does not have",
        snapshot_id=str(data["snapshot_id"]), column=column,
        producer=str(producer.get("name", "-")) if isinstance(producer, dict) else "-",
    )  # fmt: skip


def gone(meta: pq.FileMetaData, column: str) -> bool:
    """The file lacks `column`, or its footer says null in every row; False when it cannot say.
    The open's checks of 4.4-3 read it (#705)."""
    if column not in meta.schema.names:
        return True
    at = meta.schema.names.index(column)
    stats = [meta.row_group(g).column(at).statistics for g in range(meta.num_row_groups)]
    if any(s is None or not s.has_null_count for s in stats):
        return False
    return bool(sum(s.null_count for s in stats) == meta.num_rows)


def _cells(
    path: Path,
    meta: pq.FileMetaData,
    ids: tuple[str, ...],
    dates: NDArray[np.datetime64],
    wanted: Sequence[str],
    optional: Sequence[str],
    drops: tuple[NDArray[Any], NDArray[np.datetime64], tuple[np.datetime64, np.datetime64]],
) -> tuple[
    NDArray[np.intp],
    NDArray[np.intp],
    pa.Table,
    list[tuple[str, NDArray[np.intp]]],
    NDArray[np.intp],
]:
    """A file's rows that fall in the block, with their row and column numbers; the `optional`
    columns are read when the file has them (`meta`, its footer). The dictionary of
    `instrument_id` is mapped to column numbers once, then each row's index is looked up in
    that small table (5.3.1, A-05). `ids` is sorted; when it is empty no row is kept and only
    the unknown instruments are looked for (#888). Last, by cause, the rows
    dated in the span `(low, high)` that `drops` gives with the known ids and the sessions,
    left out for an unknown `instrument_id` or for a day that is no session (#866). Last, the
    file row number of each kept row."""
    known, sessions, (low, high) = drops
    names = set(meta.schema.to_arrow_schema().names)
    columns = list(dict.fromkeys([*wanted, *(c for c in optional if c in names)]))
    table = pq.read_table(path, columns=columns, read_dictionary=[ID])
    sorted_ids = np.array(ids, dtype=object)
    cols, strangers = [], []
    for chunk in table[ID].chunks:
        words = np.array(chunk.dictionary.to_pylist(), dtype=object)
        if ids:
            at = np.minimum(np.searchsorted(sorted_ids, words), len(ids) - 1)
            lookup = np.where(sorted_ids[at] == words, at, -1)
        else:
            lookup = np.full(len(words), -1, dtype=np.intp)
        indices = chunk.indices.to_numpy(zero_copy_only=False)
        cols.append(lookup[indices])
        strangers.append(~np.isin(words, known)[indices])
    col = np.concatenate(cols) if cols else np.zeros(0, np.intp)
    days = table["session_date"].to_numpy(zero_copy_only=False).astype("datetime64[D]")
    row = np.minimum(np.searchsorted(dates, days), len(dates) - 1)
    keep = (col >= 0) & (dates[row] == days)
    picked = np.flatnonzero(keep)
    inside = (days > low) & (days < high)
    unknown = np.concatenate(strangers) if strangers else np.zeros(0, np.bool_)
    left = [
        ("unknown_instrument", np.flatnonzero(unknown & inside)),
        ("not_a_session", np.flatnonzero((col >= 0) & inside & ~np.isin(days, sessions))),
    ]
    return row[keep], col[keep], table.take(pa.array(picked)), left, picked


def _available(
    source: str, table: pa.Table, calendar: Calendar, rows: NDArray[np.intp]
) -> NDArray[np.datetime64]:
    """Each bar's `ts_available` from `bars_availability`'s source (4.6, TDS 6.2): the
    session's `ts_close`, the column as it is, or `ts_end` (a null one is the session close,
    TDS 5.5) plus 5.1.2's delay."""
    close = calendar.ts_close[rows]
    if source == "ts_close":
        return close
    if source == "ts_end" and source not in table.column_names:
        return close + calendar.ready_delay
    stamps: NDArray[np.datetime64] = table[source].to_numpy(zero_copy_only=False)
    stamps = stamps.astype("datetime64[us]")
    if source != "ts_end":
        return stamps
    ended: NDArray[np.datetime64] = np.where(np.isnat(stamps), close, stamps)
    return ended + calendar.ready_delay
