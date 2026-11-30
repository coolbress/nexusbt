"""`market_view(snapshot, market, start, end)`: one market of a snapshot as the session loop's
runner reads it (`contracts.MarketView`; #918). Nothing here decides a rule: the bars, the
calendar, the lots, the halts, the delistings and the resolver, as the package gives them."""

from __future__ import annotations

import datetime as dt
import functools
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt.config.packs import load_pack
from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import MarketView, ResolvedActions
from nexusbt.data._datasets import dataset
from nexusbt_tds.actions import resolve

if TYPE_CHECKING:
    from nexusbt.data import Snapshot
    from nexusbt_tds.manifest import Manifest


def _rows(manifest: Manifest, kind: str) -> pa.Table | None:
    """The rows of the dataset of `kind` the engine reads, None without one."""
    entry = dataset(manifest.data, kind)
    files = [pq.read_table(manifest.root / f["path"]) for f in (entry or {}).get("files", [])]
    return pa.concat_tables(files, promote_options="default") if files else None


def _utc(when: np.datetime64) -> dt.datetime:
    naive: dt.datetime = when.astype("datetime64[us]").item()
    return naive.replace(tzinfo=dt.UTC)


def _resolver(events: pa.Table | None) -> Any:
    """The resolver at an instant over `events`, read once; the same instant resolves once."""

    @functools.lru_cache(maxsize=4)
    def at(ts: dt.datetime | None) -> ResolvedActions:
        return ResolvedActions({} if events is None else resolve(events, ts).chains)

    return at


def _halts(table: pa.Table | None, ids: tuple[str, ...],
           dates: np.ndarray) -> np.ndarray | None:  # fmt: skip
    """`tradability_daily`'s `halted_full_day` on the block's cells; a null or absent row is
    not a halt (5.6.5, `unknown_tradability = assume_tradable`)."""
    if table is None:
        return None
    halted = np.zeros((len(dates), len(ids)), np.bool_)
    column = {i: k for k, i in enumerate(ids)}
    row = {d: k for k, d in enumerate(dates.astype("datetime64[D]").tolist())}
    for r in table.select([ID, "session_date", "halted_full_day"]).to_pylist():
        if r["halted_full_day"] and r[ID] in column and r["session_date"] in row:
            halted[row[r["session_date"]], column[r[ID]]] = True
    return halted


def _lots(table: pa.Table | None, ids: tuple[str, ...]) -> np.ndarray:
    """Each instrument's `lot_size`, a whole number of shares. A null one takes the pack's lot
    with an `assumptions` line, and a 0 is E13 (4.7, G-133): T3.13c's, so it stops here."""
    given: Mapping[str, Any] = {}
    if table is not None:
        given = dict(zip(table[ID].to_pylist(), table["lot_size"].to_pylist(), strict=True))
    lots = [given.get(i) for i in ids]
    if any(lot is None or not math.isfinite(lot) or lot < 1 or lot != int(lot) for lot in lots):
        raise NotImplementedError("a lot_size that is null, or no positive whole number:"
                                  " the pack's lot or E13, T3.13c")  # fmt: skip
    return np.array(lots, np.int64)


def _closes_before(snapshot: Snapshot, market: str, dates: np.ndarray,
                   ids: tuple[str, ...]) -> tuple[np.ndarray, np.ndarray]:  # fmt: skip
    """Each of `ids`' last valid raw close on a session of `dates`, the calendar's sessions
    before the view, and that session's calendar position: NaN and -1 without one. Valid is
    what the loop values at, a close above 0 (5.6.3 (6), `_marks.valuation_prices`)."""
    close, session = np.full(len(ids), np.nan), np.full(len(ids), -1, np.int64)
    if not len(dates):
        return close, session
    past = snapshot.market_block(market, ("close",), dates)
    rows = np.searchsorted(dates, past.dates)
    values = past.values["close"]
    valid = np.isfinite(values) & (values > 0)
    columns = {name: k for k, name in enumerate(past.instrument_ids)}
    for j, name in enumerate(ids):
        if name in columns:
            k = columns[name]
            hit = np.flatnonzero(valid[:, k])
            if len(hit):
                close[j], session[j] = values[hit[-1], k], rows[hit[-1]]
    return close, session


def market_view(snapshot: Snapshot, market: str, start: dt.date, end: dt.date) -> MarketView:
    """`market`'s sessions from `start` to `end` of a snapshot opened for `backtest` (4.3:
    raw bars with `obs_status`, `corporate_actions`, `delistings`)."""
    if "backtest" not in snapshot.capabilities.features:
        raise ValueError("open the snapshot with required=CapabilityRequest({'backtest'})")
    manifest, info = snapshot._manifest, snapshot.markets[market]
    calendar = snapshot.calendar(market)
    begin, last = calendar.align(start, end)
    block = snapshot.market_block(market, ("open", "close"), calendar.dates[begin : last + 1])
    instruments = _rows(manifest, "instruments")
    mine = None if instruments is None else instruments.filter(
        pc.is_in(instruments[ID], pa.array(block.instrument_ids)))  # fmt: skip
    events = _rows(manifest, "corporate_actions")
    if events is not None and mine is not None:
        events = events.filter(pc.is_in(events[ID], mine[ID]))
    exits = _rows(manifest, "delistings")
    rows = () if exits is None else tuple(
        r for r in exits.to_pylist() if r[ID] in block.instrument_ids)  # fmt: skip
    producer = manifest.data.get("producer")
    pack = load_pack((info.rules or market).split("@")[0])["pack"]
    if "minor_unit" not in pack:  # the generic pack's comes from the snapshot's markets
        raise NotImplementedError(f"market {market} under the generic pack: its minor unit")
    ids = block.instrument_ids
    halts = _halts(_rows(manifest, "tradability_daily"), ids, block.dates)
    before, at = _closes_before(snapshot, market, calendar.dates[:begin], ids)
    return MarketView(
        market=market, snapshot_id=snapshot.id,
        producer=str(producer.get("name", "-")) if isinstance(producer, dict) else "-",
        currency=info.currency, minor_unit=int(pack["minor_unit"]),
        calendar=tuple(calendar.dates.astype("datetime64[D]").tolist()),
        ts_open=tuple(_utc(t) for t in calendar.ts_open), first=begin, instruments=ids,
        lot=_lots(mine, ids), open_price=block.values["open"],
        close_price=block.values["close"], obs_status=block.obs_status,
        halted_full_day=halts, actions=_resolver(events), delistings=rows,
        close_before=before, close_before_session=at,
    )  # fmt: skip
