"""`market_view(snapshot, market, start, end)`: one market of a snapshot as the session loop's
runner reads it (`contracts.MarketView`; #918). Nothing here decides a rule: the bars, the
calendar, the lots, the halts, the price-limit facts, the delistings and the resolver, as the
package gives them."""

from __future__ import annotations

import datetime as dt
import functools
import math
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt.config.packs import load_pack
from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import AccountingDataError, CapabilityError, MarketView, ResolvedActions
from nexusbt.data import _f13
from nexusbt.data._actions import declaration, declared_pay_dates, with_declared_pay_dates
from nexusbt.data._datasets import dataset
from nexusbt.data._limits import price_limits
from nexusbt.data._statutory import statutory_bps
from nexusbt_tds.actions import CASH_DISTRIBUTIONS, resolve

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


def _lots(table: pa.Table | None, ids: tuple[str, ...], market: str, pack_lot: int | None,
          source: tuple[str, str]) -> tuple[np.ndarray, tuple[str, ...]]:  # fmt: skip
    """Each instrument's lot (5.6.1, G-133): its `lot_size`, or where that is null the market
    pack's `[orders] lot_size`, with the `assumptions` sentence that says so. E13 before the
    run where neither gives one, and for a `lot_size` that is no positive whole number: a lot
    of 1 is never assumed. `source`: the snapshot's id and the producer's name, for E13."""
    given: Mapping[str, Any] = {}
    # a package with no lot known has no such column (TDS's CSV import leaves it out): null
    if table is not None and "lot_size" in table.column_names:
        given = dict(zip(table[ID].to_pylist(), table["lot_size"].to_pylist(), strict=True))
    lots = [given.get(i) for i in ids]
    pairs = list(zip(ids, lots, strict=True))
    bad = [i for i, x in pairs
           if x is not None and not (math.isfinite(x) and x >= 1 and x == int(x))]  # fmt: skip
    if bad:
        raise _no_lot(f"lot_size is not a positive whole number for {len(bad)} instruments in"
                      f" {market}", bad, "give each a positive whole instruments.lot_size, or"
                      " leave it null for the pack's lot", source)  # fmt: skip
    null = [i for i, x in pairs if x is None]
    if null and pack_lot is None:
        what = f"lot_size unknown for {len(null)} instruments in {market}"
        raise _no_lot(what, null, "give instruments.lot_size or the pack's [orders] lot_size",
                      source)  # fmt: skip
    said = (f"lot {pack_lot} from the {market} pack ({len(null)} instruments)",) if null else ()
    return np.array([pack_lot if lot is None else lot for lot in lots], np.int64), said


def _no_lot(what: str, ids: list[str], fix: str, source: tuple[str, str]) -> AccountingDataError:
    snapshot, producer = source
    return AccountingDataError(
        what=f"{what}: {', '.join(ids)}",
        where=f"snapshot {snapshot} instruments",
        why="quantities are whole lots, and a lot of 1 is never assumed (5.6.1)",
        fix=fix,
        more="spec 5.6.1 and 6.6 E13",
        layer=f"data — snapshot {snapshot} / instruments / column lot_size / producer {producer}",
    )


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


def _volumes_before(snapshot: Snapshot, market: str, dates: np.ndarray,
                    ids: tuple[str, ...]) -> tuple[np.ndarray, np.ndarray]:  # fmt: skip
    """`ids`' raw volume and the block's state codes on the sessions `dates`, a row a session:
    NaN and -1 (no bar) for a name the block over those sessions does not hold."""
    volume = np.full((len(dates), len(ids)), np.nan)
    status = np.full((len(dates), len(ids)), -1, np.int8)
    if not len(dates):
        return volume, status
    past = snapshot.market_block(market, ("volume",), dates)
    columns = {name: k for k, name in enumerate(past.instrument_ids)}
    rows = np.searchsorted(dates, past.dates)
    for j, name in enumerate(ids):
        if name in columns:
            volume[rows, j] = past.values["volume"][:, columns[name]]
            status[rows, j] = past.obs_status[:, columns[name]]
    return volume, status


def _names(snapshot: Snapshot, market: str, ids: tuple[str, ...]) -> tuple[
    pa.Table | None, str, dict[str, Any], np.ndarray, tuple[str, ...]
]:  # fmt: skip
    """What the view takes from `instruments` and the market's pack for the columns `ids`,
    refusing what they show to be unusable: their rows, the producer's name, the pack's
    `[pack]` table, and their lots with the `assumptions` sentence."""
    manifest, info = snapshot._manifest, snapshot.markets[market]
    instruments = _rows(manifest, "instruments")
    mine = None if instruments is None else instruments.filter(
        pc.is_in(instruments[ID], pa.array(ids)))  # fmt: skip
    producer = manifest.data.get("producer")
    named = str(producer.get("name", "-")) if isinstance(producer, dict) else "-"
    rules = load_pack((info.rules or market).split("@")[0])
    pack = rules["pack"]
    if "minor_unit" not in pack:  # the generic pack's comes from the snapshot's markets
        raise NotImplementedError(f"market {market} under the generic pack: its minor unit")
    lot, said = _lots(mine, ids, market, rules.get("orders", {}).get("lot_size"),
                      (snapshot.id, named))  # fmt: skip
    return mine, named, pack, lot, said


def _listing_sessions(mine: pa.Table | None, ids: tuple[str, ...],
                      dates: np.ndarray) -> np.ndarray | None:  # fmt: skip
    """Each of `ids`' listing session (5.6.5): the calendar position of its `listed_on` where
    `listed_on_censored` is `false`; -1 where the flag is `true` or null (TDS 5.1: only
    `false` says the listing was that day), where the column is absent, or where the day is
    not a session of `dates`. `None` without an `instruments` table."""
    if mine is None:
        return None
    found = np.full(len(ids), -1, np.int64)
    if "listed_on_censored" not in mine.column_names:
        return found
    listed = zip(mine["listed_on"].to_pylist(), mine["listed_on_censored"].to_pylist(),
                 strict=True)  # fmt: skip
    given = dict(zip(mine[ID].to_pylist(), listed, strict=True))
    days = dates.astype("datetime64[D]")
    for j, name in enumerate(ids):
        day, censored = given.get(name, (None, None))
        if day is None or censored is not False:
            continue
        k = int(np.searchsorted(days, np.datetime64(day, "D")))
        if k < len(days) and days[k] == np.datetime64(day, "D"):
            found[j] = k
    return found


def _built_exits(mine: pa.Table | None, rows: tuple[dict[str, Any], ...],
                 sessions: list[dt.date], watermark: str | None, block: Any,
                 before: np.ndarray, at: np.ndarray) -> tuple[dict[str, Any], ...]:  # fmt: skip
    """4.5 F-13's rows for the view's instruments that left with no `delistings` row: their
    last valid raw close in the view, else before it (`before`, at calendar position `at`)."""
    if mine is None:
        return ()
    ends = None if watermark is None else dt.date.fromisoformat(watermark)
    lacking = _f13.missing(mine.to_pylist(), rows, sessions, ends)
    ids, dates = list(block.instrument_ids), block.dates.astype("datetime64[D]").tolist()
    closes = block.values["close"]
    built = []
    for name, exit_date in sorted(lacking.items()):
        k = ids.index(name)
        hit = np.flatnonzero(np.isfinite(closes[:, k]) & (closes[:, k] > 0))
        if len(hit):
            price, day = float(closes[hit[-1], k]), dates[hit[-1]]
        else:
            price, day = float(before[k]), sessions[at[k]] if at[k] >= 0 else None
        built.append(_f13.built(name, exit_date, price, day))
    return tuple(built)


def check_lots(snapshot: Snapshot, market: str, start: dt.date, end: dt.date) -> None:
    """What `market_view` of the same period would refuse from `instruments` and the pack,
    a lot that cannot be used (E13), with no bar read: for a run to call before it starts
    (#919 Decisions, 37). A bar that cannot be read stays the view's, in a started run."""
    calendar = snapshot.calendar(market)
    begin, last = calendar.align(start, end)
    _names(snapshot, market, snapshot.block_columns(market, calendar.dates[begin : last + 1]))


def check_pay_dates(snapshot: Snapshot, market: str) -> None:
    """5.6.11, before a backtest starts (#919 Decision 48): a cash distribution row of `market`
    (a `cash_dividend`, `special_dividend` or `return_of_capital`, #1083 Decision 5) with no
    `pay_date`, wherever it is, and no `pay_date_when_missing` declaration in the package is
    E18, naming the declaration to add. A declaration of neither form is E14 here, before the
    run, as the resolver's reading of it would be (`_actions.declared_pay_dates`)."""
    manifest = snapshot._manifest
    events, instruments = _rows(manifest, "corporate_actions"), _rows(manifest, "instruments")
    if events is None or instruments is None:
        return
    ids = instruments.filter(pc.equal(instruments["market"], market))[ID]
    kinds = pa.array(sorted(CASH_DISTRIBUTIONS))
    rows = events.filter(pc.and_(pc.is_in(events["kind"], kinds),
                                 pc.is_in(events[ID], ids)))  # fmt: skip
    lacking = int(pc.sum(pc.is_null(rows["pay_date"]).cast(pa.int64())).as_py() or 0)
    if (declared := declaration(manifest)) is not None:
        declared_pay_dates(rows, declared, snapshot.id)  # E14 where it gives no date
    elif lacking:
        raise CapabilityError(
            what=f"backtest needs a pay date for each cash distribution: {lacking} of {market}'s"
            " have none, and the package declares no pay_date_when_missing",
            where=f"dataset corporate_actions, market {market}",
            why="the engine does not estimate a missing pay date; the package declares when"
                " dividend cash arrives (5.6.11)",
            fix='add to the params of corporate_actions: "pay_date_when_missing": {"rule":'
                ' "ex_date"} (cash on the ex-date) or {"calendar_days": N} (N days after it)',
            more="spec 5.6.11 and TDS 5.11",
            layer=f"data — snapshot {snapshot.id} / corporate_actions / pay_date / producer -",
        )  # fmt: skip


def delisted_in_period(
    snapshot: Snapshot, members: Collection[str], start: dt.date, end: dt.date
) -> tuple[int, int]:
    """5.7's "Delisted in the period" row: `(d, u)`, `u` the instruments the universe held at
    any decision (`members`) and `d` those whose delisting, the `delistings` row's `exit_date`
    or `instruments.delisted_on` (equal, TDS R008), falls from `start` to `end`, both days
    included; the caller gives the run's first and last valuation dates. A name is counted once
    if either source has a date in the period. Zero is a number: a package with neither gives
    `d = 0` (3.9 headline rule 11, G-135)."""
    manifest = snapshot._manifest
    held = set(members)
    gone: set[str] = set()
    for kind, column in (("instruments", "delisted_on"), ("delistings", "exit_date")):
        rows = _rows(manifest, kind)
        if rows is None or column not in rows.column_names:
            continue
        for iid, day in zip(rows[ID].to_pylist(), rows[column].to_pylist(), strict=True):
            if iid in held and day is not None and start <= day <= end:
                gone.add(iid)
    return len(gone), len(held)


def market_view(snapshot: Snapshot, market: str, start: dt.date, end: dt.date,
                volume: bool = False, adv_window: int = 20) -> MarketView:  # fmt: skip
    """`market`'s sessions from `start` to `end` of a snapshot opened for `backtest` (4.3:
    raw bars with `obs_status`, `corporate_actions`, `delistings`). `volume`: the bars'
    volume too, and that of the `adv_window` sessions before `start` that 5.6.6's ADV reads;
    a package that holds none then stops with E18, and is not asked for it otherwise. With
    it, the bars' optional `open_auction_volume` where they hold the column (5.6.6)."""
    if "backtest" not in snapshot.capabilities.features:
        raise ValueError("open the snapshot with required=CapabilityRequest({'backtest'})")
    manifest, info = snapshot._manifest, snapshot.markets[market]
    calendar = snapshot.calendar(market)
    begin, last = calendar.align(start, end)
    auction = volume and _bars_hold(snapshot, AUCTION)
    asked = ("open", "close", "volume", *[AUCTION] * auction) if volume else ("open", "close")
    block = snapshot.market_block(market, asked, calendar.dates[begin : last + 1])
    ids = block.instrument_ids
    mine, named, pack, lot, said = _names(snapshot, market, ids)
    events = _rows(manifest, "corporate_actions")
    if events is not None and mine is not None:
        events = events.filter(pc.is_in(events[ID], mine[ID]))
    if events is not None:
        events = with_declared_pay_dates(manifest, events)
    exits = _rows(manifest, "delistings")
    rows = () if exits is None else tuple(
        r for r in exits.to_pylist() if r[ID] in block.instrument_ids)  # fmt: skip
    daily = _rows(manifest, "tradability_daily")
    if daily is not None:  # the view's cells only, before any row is read into Python
        first, end = (d.astype("datetime64[D]").item() for d in (block.dates[0], block.dates[-1]))
        days = daily["session_date"]
        daily = daily.filter(pc.and_(pc.is_in(daily[ID], pa.array(ids)), pc.and_(
            pc.greater_equal(days, first), pc.less_equal(days, end))))  # fmt: skip
    halts = _halts(daily, ids, block.dates)
    rules = load_pack((info.rules or market).split("@")[0])
    limits, no_limit = price_limits(daily, _rows(manifest, "market_rules"), mine, ids,
                                    block.dates, block.obs_status != -1, market, rules)  # fmt: skip
    before, at = _closes_before(snapshot, market, calendar.dates[:begin], ids)
    window = calendar.dates[max(0, begin - adv_window) : begin]
    past = _volumes_before(snapshot, market, window, ids) if volume else (None, None)
    sessions = calendar.dates.astype("datetime64[D]").tolist()
    rows += _built_exits(mine, rows, sessions, info.complete_through_session,
                         block, before, at)  # fmt: skip
    return MarketView(
        market=market, snapshot_id=snapshot.id, producer=named,
        currency=info.currency, minor_unit=int(pack["minor_unit"]),
        calendar=tuple(calendar.dates.astype("datetime64[D]").tolist()),
        ts_open=tuple(_utc(t) for t in calendar.ts_open), first=begin, instruments=ids,
        lot=lot, assumptions=said, open_price=block.values["open"],
        close_price=block.values["close"], obs_status=block.obs_status,
        halted_full_day=halts, actions=_resolver(events), delistings=rows,
        close_before=before, close_before_session=at, no_price=block.no_price,
        volume=block.values.get("volume"), volume_before=past[0], status_before=past[1],
        open_auction_volume=block.values.get(AUCTION),
        price_limits=limits, no_limit=no_limit,
        statutory_bps=statutory_bps(mine, ids, block.dates, market, rules),
        listing_session=_listing_sessions(mine, ids, calendar.dates),
    )  # fmt: skip


#: TDS 5.5's optional bars column that only an open-phase fill's cap reads (5.6.6).
AUCTION = "open_auction_volume"


def _bars_hold(snapshot: Snapshot, column: str) -> bool:
    """Whether the bars' files hold `column`: every file of the dataset has the same columns
    (TDS 3.6, checked at open), so the first file's footer says it."""
    bars = dataset(snapshot._manifest.data, "bars")
    if bars is None or not bars["files"]:
        return False
    return column in pq.read_schema(snapshot._manifest.root / bars["files"][0]["path"]).names
