"""The thin backtest of one market, run and sealed (3.8, 5.6, 5.9; T3.13c, #919): after
`prepare` has refused what the settings and arguments refuse, and `check_lots` a lot that
cannot be used, the run starts, then the targets, the session loop, the metrics and the
sealed files. A graph the data cannot give, and a bar or a later read that fails, stop a
started run, which is aborted: the index keeps its row, `aborted`, and releases its pin; an
empty root pin stays. An `instruments` table that cannot be read can fail before the start,
at `check_lots`, leaving no run. The decisions named are #919's. `compute` is imported by
what runs it."""

from __future__ import annotations

import datetime as dt
import json
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexusbt import api
from nexusbt.accounting import AccountState
from nexusbt.accounting._delistings import policy_sources
from nexusbt.accounting._dividends import estimated_used, paid_before_ex
from nexusbt.api import _backtest, _inputs, _orders, _record, _rerun
from nexusbt.api._daily import daily_table
from nexusbt.api._headline import is_parity, statutory_said
from nexusbt.api._prepare import prepare
from nexusbt.api._tables import account_events_table, decisions_table, orders_table
from nexusbt.artifacts._tables import ACCOUNT_EVENTS_KEY, DAILY_KEY, DECISIONS_KEY, ORDERS_KEY
from nexusbt.config._places import Place
from nexusbt.contracts import (
    ID_COLUMN,
    CollateralWarning,
    ExecutionAtPolicy,
    PinsPolicy,
    TerminalRule,
    VolumeCapPolicy,
)
from nexusbt.data import (
    DataConfig,
    _snapshot_folder,
    check_lots,
    check_pay_dates,
    datasets_with_rows,
    delisted_in_period,
    dropped_rows,
    estimated_pay_dates,
    market_view,
    no_price_rows,
    paid_before_ex_warned,
    paid_dates_moved,
    table_value_hash,
    tradability_warned,
    unvalued_warned,
)
from nexusbt.data._capabilities import ex_is_record_said, unverified_said
from nexusbt.data._capabilities import said as fallbacks_said
from nexusbt.execution import simulate
from nexusbt.research._metrics import excess_rate, metrics

if TYPE_CHECKING:
    from nexusbt.api._strategy import Strategy
    from nexusbt.data import Calendar, Snapshot

#: What makes a row of `targets.parquet` one row, for its value hash: a name at a decision.
_TARGET_KEY = ("decision_id", ID_COLUMN)


def _ruined(market: str, day: dt.date, snapshot_id: str) -> CollateralWarning:
    """6.6 E38 for a long-only sleeve's ruin (5.6.7)."""
    return CollateralWarning(
        what=f"sleeve {market} ruined on {day}: new orders stopped",
        where=f"sleeve {market}",
        why="a long-only sleeve worth 0 or less with nothing owed to it is ruined (5.6.7)",
        fix="nothing to fix; the sleeve's holdings and cash are gone and nothing is owed to it",
        more="spec 5.6.7",
        layer=f"data — snapshot {snapshot_id} / dataset - / column - / producer -",
    )  # fmt: skip


def _lines(opened: Snapshot, market: str, calendar: Calendar, lots: tuple[str, ...]) -> list[str]:
    """The data's lines true of a run of `market` (19): its fallbacks, its calendar's, its
    lots'. Another market's untested rules or fallback is not the run's; the run's own market
    is never untested, and the open counted its literal ratios alone."""
    opens = (s for s in opened.assumptions if not s.startswith("untested market rules:"))
    own = fallbacks_said([f for f in opened.fallbacks if f.market == market])
    return [*opens, *own, *filter(None, [calendar.said()]), *lots]


def run_backtest(
    strategy: Strategy,
    given: Mapping[str, Mapping[str, Any]],
    params: Mapping[str, Any],
    *,
    place: Place = Place.BACKTEST,
    also: Mapping[str, Mapping[str, Any]] | None = None,
    entry: Path | None = None,
    command: Mapping[str, Any] | None = None,
) -> api.Run:
    """One linear run, sealed with `manifest.json`, `metrics.json`, its tables and
    `source/` (#919 Decisions, 22). `given` are `backtest()`'s settings, table → key →
    value. The command line gives `place`, `also` (its `--set`s), `entry` and the `command` that
    `source/command.json` keeps (Decision 44); Python's entry is `__main__`'s file."""
    from nexusbt.artifacts import RunStore  # only a saved run opens the store
    from nexusbt.artifacts._runstore import run_h6

    how: dict[str, Any] = {"place": place, "also": also} if command else {}  # else as before
    got = prepare(strategy, given, params, **how)
    config, opened, market, grid = got.config, got.snapshot, got.market, got.grid
    check_lots(opened, market, grid.start, grid.end)  # E13 before the run (Decisions, 37)
    check_pay_dates(opened, market)  # E18 before the run (Decision 48)
    if entry is None:
        file = getattr(sys.modules.get("__main__"), "__file__", None)
        entry = Path(file) if file else None
    store = RunStore(Path(config.values["runs"]["dir"]),
                     family_id=config.values["research"]["family_id"])  # fmt: skip
    data = DataConfig(_snapshot_folder(opened), pins=PinsPolicy(config.values["data"]["pins"]))
    # the values as given, not the manifest's masked ones: two paths are two runs, and
    # `source/`, which keeps them, stays on this machine (5.9.3; the note from #1002)
    asked = {"params": got.params, "start": grid.start.isoformat(),
             "end": grid.end.isoformat(),
             "capital": config.values["defaults"]["capital"]}  # fmt: skip
    h6 = run_h6(strategy.graph_hash, asked, got.sim, opened.semantic_hash)
    txn = api._begin_run(
        store, opened, data, "backtest", entry.stem if entry else "interactive",
        graph_hash=strategy.graph_hash, params=asked, settings=got.sim,
        **_rerun.index_columns("backtest", h6),
    )  # fmt: skip
    try:
        held: set[str] = set()  # the universe's instruments at any decision (5.7)
        found, left = _inputs.targets(
            strategy, opened, config, grid, params, api.schema_registry, members=held,
            lag=got.knobs.information_lag_sessions,
        )  # fmt: skip
        said_e30: list[str] = []  # the E30 lines this run says, its warnings (6.6 (c))
        said_e30 += [f"E30 {ex_is_record_said(f.count)}" for f in opened.fallbacks
                     if f.id == "F-05" and f.market == market]  # 4.5 F-05's count  # fmt: skip
        said_e30 += [f"E30 {unverified_said(f.market, f.count)}" for f in opened.fallbacks
                     if f.id == "F-09" and f.market == market]  # 4.5 F-09's  # fmt: skip
        dropped = dropped_rows(opened, set(left), said_e30)  # one E30 (4.4 step 5, #866)
        # The volume cap (5.6.6) and the preset's tradability (5.6.15) read the bars' volume.
        view = market_view(opened, market, grid.start, grid.end, volume=True,
                           adv_window=got.knobs.adv_window)  # fmt: skip
        # The default cap read the bars' `open_auction_volume`: a run that fills at the open
        # (5.6.6; #1154 Decisions 3). A close run reads it nowhere and says nothing of it.
        auction = (view.open_auction_volume is not None
                   and got.knobs.at is ExecutionAtPolicy.OPEN
                   and got.knobs.capacity_basis == "lagged_adv"
                   and got.knobs.volume_cap is VolumeCapPolicy.SESSION)  # fmt: skip
        no_price = no_price_rows(opened, set(left) | view.no_price, said_e30)  # (4.4, #874)
        if got.knobs.tradability_rules == "on":  # the preset reads no halt or limit (5.6.15)
            tradability_warned(opened, view, said_e30)  # 5.6.5's E30s (#1086)
        start = AccountState.start(len(view.instruments), got.capital)
        result = simulate(found, view, got.knobs, start, None)
        paid_dates_moved(opened, int(result.state.booked_paid_moved.sum()), said_e30)
        paid_before_ex_warned(opened, paid_before_ex(result.state, view.calendar), said_e30)
        unvalued_warned(opened, *result.unvalued, said_e30)  # 5.6.12, G-115
        estimated_pay_dates(opened, estimated_used(result.state), said_e30)  # 6.6 E28
        valued = _backtest.series(result, found, view)
        rate, days = got.sim["cash_rate_bps"], got.pack["shorting"]["day_count"]
        measured = metrics(valued.dates, valued.nav, excess_rate(valued.dates, rate, days),
                           valued.turnovers, ruined=result.state.ruined)  # fmt: skip
        calendar = opened.calendar(market)
        run_days = view.calendar[view.first : view.first + len(view.open_price)]
        statutory = statutory_said(got.sim, market, view.statutory_bps, run_days)
        said = _record.assumptions(got.sim, _lines(opened, market, calendar, view.assumptions),
                                   market=market, user_functions=got.user_functions,
                                   limits="price_limits" in got.pack,
                                   statutory=statutory, auction=auction)  # fmt: skip
        exits = TerminalRule(got.knobs.delisting_policy, got.knobs.unknown_inclusion)
        used = policy_sources(result.state, view.delistings or (), exits)
        ruled, ends = _record.delisting_policies(*used)
        said += ends + _record.rights_lapsed(result.state, view.currency, view.minor_unit)
        policy = _record.availability_policy(opened._manifest.data.get("policies"))
        decided = decisions_table(grid, opened.id, opened.semantic_hash, policy)
        work = txn.folder  # a big table's sorted rows go here, never to the system's folder
        decided_hash = table_value_hash(decided, DECISIONS_KEY, work)
        txn.write_table("decisions", decided, value_sha256=decided_hash)
        table = found.table
        txn.write_table("targets", table, value_sha256=table_value_hash(table, _TARGET_KEY, work))
        ids = found.coverage["decision_id"].to_pylist()
        rule = "zipline_close" if is_parity(got.sim) else "close"  # 5.6.15's fill record
        orders = orders_table(result, view, calendar, grid, ids, start, rule)
        txn.write_table("orders", orders,
                        value_sha256=table_value_hash(orders, ORDERS_KEY, work))  # fmt: skip
        sleeve = ids[0].split(":")[0] if ids else market  # `{sleeve}:{YYYYMMDD}:{clock}`
        events = account_events_table(orders, result, view, calendar, sleeve, start)
        events_hash = table_value_hash(events, ACCOUNT_EVENTS_KEY, work)
        txn.write_table("account_events", events, value_sha256=events_hash)
        daily = daily_table(events, orders, result, view, valued.dates, valued.decided, start)
        txn.write_table("daily", daily, value_sha256=table_value_hash(daily, DAILY_KEY, work))
        at_end = _record.end_of_run(result, view.calendar)
        txn.write_json("metrics", _record.metrics_document(measured, said) | at_end)
        api._capture(txn, entry, command)
        level = str(config.values["data"]["verify"])
        if _rerun.ACTIVE is not None and level == "manifest":
            level = "schema"  # `open_snapshot(sha256=True)` reads at no lower level (3.8)
        counts, lines = _record.run_warnings(opened.warnings, said_e30)
        kept = opened._recorded()["data"] | {
            "tds_version": opened._manifest.data.get("tds_version"),
            "check_level": level,
            "warnings": counts, "verified_stamp": None,
        }  # fmt: skip
        if opened.unchecked and level != "full":  # the details' `checks` line (3.9)
            kept["unchecked_datasets"] = datasets_with_rows(opened)
        if dropped:
            kept["dropped"] = [dict(r) for r in dropped]
        if no_price:
            kept["no_price"] = [dict(r) for r in no_price]
        gone, universe = delisted_in_period(opened, held, valued.dates[0], valued.dates[-1])
        kept["delisted_in_period"] = {"delisted": gone, "universe": universe}  # always (5.7)
        kept["orders"] = _orders.counts(result, auction=auction)  # the `orders` line (3.9)
        info = opened.markets[market]
        txn.set_manifest(dict(got.fields) | {
            "policies": got.fields["policies"] | {"delisting": ruled},
            "kind": "backtest", "snapshot_id": opened.id,
            "snapshot_semantic_hash": opened.semantic_hash,
            "snapshot_value_hash": opened.value_hash,
            "snapshot_physical_hash": opened.physical_hash,
            "decision_contexts_hash": decided_hash,
            "markets": _record.masked_text({market: {
                "calendar_id": info.calendar_id, "currency": info.currency,
                "rules_pack": info.rules or "untested",
                "calendar_sources": _record.masked_sources(calendar.sources)}}),
            "data": _record.masked_text(kept), "assumptions": said,
        } | ({"warnings": _record.masked_text(lines)} if lines else {}))  # fmt: skip
        sealed = txn.seal()
    except BaseException:
        txn.abort()
        if txn.aborted:  # not one already renamed: seal recovery's, which may still seal it
            api._unpin(store, opened.id, txn.run_id)
        raise
    _rerun.sealed(sealed.run_id)
    if result.state.ruined:  # E38 of a run that is saved: a failed one has warned of nothing
        day = view.calendar[result.state.ruined_session]
        warnings.warn(str(_ruined(market, day, opened.id)), stacklevel=3)
    manifest = json.loads((sealed.path / "manifest.json").read_text(encoding="utf-8"))
    return api.Run(sealed.run_id, sealed.path, manifest,
                   metrics=_record.metric_table(measured, len(valued.dates)))  # fmt: skip
