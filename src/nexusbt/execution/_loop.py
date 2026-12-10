"""The session loop's skeleton (spec 5.6.3): the seven phases of one session, in order.

Market orders at no cost: one fills at its phase's raw price, moved against the order by
`slippage_bps` where a preset sets it (5.6.15), and not on a bar that is not
`traded`, that is halted all day, or that has no such price, nor at a price limit where the
session gives them (5.6.5, 5.6.4), where it records a `blocked` event and carries over. What a
phase does not do yet raises `NotImplementedError`
where a run would otherwise go on wrongly, or is named in its function: the fill's `avg_cost`,
the limits' price grid (T3.24), the volume cap (T3.5b), limit and stop orders (T3.6),
costs, corporate actions and receivables, and a sleeve with shorts' ruin (T4.15a).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import functools
from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np

from nexusbt.accounting import (
    AccountState,
    Event,
    _actions,
    _corrections,
    _delistings,
    _dividends,
    _journal,
    _marks,
    _mergers,
    _ratios,
    _rights,
    _state,
)
from nexusbt.contracts import (
    STATUTORY,
    AccountingDataError,
    ActionsAt,
    BandModePolicy,
    BonusSharesTradablePolicy,
    CostProfilePolicy,
    OrderTypePolicy,
    Phase,
    Resolution,
    RightsPolicy,
    SessionInputs,
    SnapshotError,
    TerminalRule,
    UnsupportedPolicy,
    VolumeCapPolicy,
)
from nexusbt.execution import _costs, _step
from nexusbt.execution import _orders as o
from nexusbt.execution._knobs import PER_SHARE, PRESET_COSTS, refuse_unapplied
from nexusbt.execution._orders import At, OrderEvent, OrderType, Purpose, Side, Status, Tif
from nexusbt.execution._sizing import filtered, place, target_shares, truncated_shares

if TYPE_CHECKING:
    from nexusbt.execution import SimConfig

Made = tuple[AccountState, list[OrderEvent]]
_WAITING = (Status.ACCEPTED, Status.TRIGGERED, Status.PARTIALLY_FILLED)
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


@dataclasses.dataclass(frozen=True, slots=True)
class StepResult:
    """One session: the state after it, the state after each phase (by `Phase`), the order
    events with the phase that made each, the sleeve's value at `close_mark` in minor units,
    which is the decision's V, and the valuation prices it was computed at, with each one's
    `_marks.MarkStatus` where the loop computed them (`None` where the session gave them).
    `entries`: what `accounting.bridge` reads of the session (`accounting.Event`)."""

    state: AccountState
    after: tuple[AccountState, ...]
    events: tuple[tuple[Phase, OrderEvent], ...]
    value_minor: int
    mark: _state.F64
    mark_status: _state.I8 | None
    entries: tuple[Event, ...] = ()


def _money(state: AccountState) -> int:
    """What `nav_economic` holds beside the holdings: cash, receivables and the amounts after
    the fact of the entitlements."""
    owed = state.receivable_amount_minor.sum() + state.entitlement_amount_minor.sum()
    return state.cash_minor + int(owed)


def value_minor(state: AccountState, session: SessionInputs) -> int:
    """Cash, each holding at the session's valuation price and the receivables, whose amounts
    the loop books known (5.6.9's `decision_value`): an entitlement of unknown amount is left
    out, and a holding with no close yet, a spun-off one before its first bar, at 0 (5.6.12)."""
    unpriced = (state.qty != 0) & ~(session.mark > 0)  # NaN is not above 0
    last = session.last_close
    if unpriced.any() and (last is None or (last[unpriced] > 0).any()):  # one that had a close
        raise AssertionError(f"session {session.session}: a holding has no valuation price")
    held = _state.position_values(state.qty, session.mark, session.minor_unit)
    return state.cash_minor + int(held.sum()) + int(state.receivable_amount_minor.sum())


def _rows(state: AccountState, *statuses: Status) -> list[int]:
    """The rebalance orders at one of `statuses`, in the table's order."""
    at = np.isin(state.order_status, statuses) & (state.order_purpose == Purpose.REBALANCE)
    return np.flatnonzero(at).tolist()


def _held_at(session: SessionInputs, ts_effective: dt.datetime) -> tuple[int, _state.I64 | None]:
    """The first session that started at or after `ts_effective`, the effective one, and the
    holdings at its start; no holdings unless the starts reach back to the session before it."""
    starts = [(s, q) for s, ts, q in session.held_at_starts if ts >= ts_effective]
    first, then = min(starts, key=lambda start: start[0], default=(-1, None))
    reached = any(s == first - 1 and ts < ts_effective for s, ts, _ in session.held_at_starts)
    return first, then if reached else None


def _held_through(state: AccountState, session: SessionInputs, held: _state.I64, i: int,
                  ex: dt.datetime) -> bool | None:  # fmt: skip
    """Instrument `i` was held at the start of the session `ex` took effect in. `None`: the
    starts do not say, and it may have been, being held now or having had an order."""
    then = _held_at(session, ex)[1]
    if then is not None:
        return bool(then[i])
    return None if held[i] or (state.order_instrument_idx == i).any() else False


def _changed_dividends(state: AccountState, session: SessionInputs, held: _state.I64,
                       config: SimConfig) -> None:  # fmt: skip
    """A cash dividend changed after its amount had effect and that was not booked: no stop
    where the name was not held at its ex-date, before or after the change; else it stops
    without choosing. One booked is `_corrections.follow`'s (5.3.3a (7))."""
    if session.actions is None or session.before is None:
        return
    changes = _dividends.changed(session.actions, session.before, config.withholding)
    unbooked = state.entitlement_event_chain_id.to_pylist()  # waiting for a split's terms
    followed = state.booked_event_chain_id.to_pylist()
    for was, r, _ in changes:
        if was.chain_id in unbooked or was.chain_id in followed:  # `publish`'s, `follow`'s
            continue
        read = [was]
        if r.effective and r.ts_effective and r.ts_effective <= session.actions.ts_open:
            read.append(r)  # a name or an ex-date it may have moved to
        holdings = []
        for v in read:
            if v.instrument_id not in session.instruments or v.ts_effective is None:
                raise AssertionError(f"{v.chain_id}: {v.instrument_id} is not in the market block")
            i = session.instruments.index(v.instrument_id)
            holdings.append(_held_through(state, session, held, i, v.ts_effective))
        if all(had is False for had in holdings):
            continue
        raise NotImplementedError("a version that changes after it took effect: 5.3.3a (7)")


def _cash_mergers(state: AccountState, session: SessionInputs, held: _state.I64) -> Made:
    """5.6.12's `cash_merger` taking effect: a long holding becomes a receivable of its
    consideration (`_delistings.merge_for_cash`, #1084). One first read after its effective
    session takes the holding at that session's start (5.3.3a (10), #1084 Decisions, 8), and
    stops where the name was traded since, rather than choose. On a name not held it is no
    stop. Either way the name's live orders are `CANCELLED(merged)` (#916 Decisions, 2, 6)."""
    now, before = session.actions, session.before
    events: list[OrderEvent] = []
    if now is None or before is None:
        return state, events
    for chain_id, r in _dividends.taking_effect(now, before, ("cash_merger",)):
        if r.instrument_id not in session.instruments or r.ts_effective is None:
            raise AssertionError(f"{chain_id}: {r.instrument_id} is not in the market block")
        i = session.instruments.index(r.instrument_id)
        if held[i] < 0:
            raise _delistings.not_built(
                session, "corporate_actions", f"cash_merger {chain_id}", r.instrument_id,
                "a held cash_merger of a short holding", "a short owes the merger's cash per"
                " share, an obligation at an exit the engine does not book yet", "5.6.12",
                ticket=None)  # fmt: skip
        q: int | None = int(held[i])
        if r.ts_effective <= before.ts_open:  # learned late: the holding at its start
            then = _held_at_ex(session, r.ts_effective)
            known = then is not None or not (held[i] or (state.order_instrument_idx == i).any())
            q = None if not known else 0 if then is None else int(then[i])
        if q is None:  # the `Feed` gives every start, and the one before the run
            raise AssertionError(f"{chain_id}: no holding of its effective start given")
        if q and q != held[i]:
            raise _delistings.not_built(
                session, "corporate_actions", f"cash_merger {chain_id}", r.instrument_id,
                "a held cash merger read after its effective session, traded since,",
                "5.3.3a (10) books the holding at its start, and the shares traded since have"
                " no consideration to take", "5.6.12", ticket=None)  # fmt: skip
        if q:
            state = _delistings.merge_for_cash(state, session, i, chain_id, r)
        state, cancelled = _cancel_orders(state, i, "merged")
        events += cancelled
    return state, events


def _cancel_orders(state: AccountState, i: int, reason: str) -> Made:
    """Instrument `i`'s live orders, `CANCELLED` by `reason`."""
    live = np.isin(state.order_status, (Status.NEW, *_WAITING))
    events = []
    for order in np.flatnonzero(live & (state.order_instrument_idx == i)).tolist():
        state, event = o.cancel(state, order, reason)
        events.append(event)
    return state, events


def _stock_mergers(state: AccountState, session: SessionInputs, held: _state.I64,
                   config: SimConfig, now: ActionsAt, before: ActionsAt) -> Made:  # fmt: skip
    """5.6.12's stock and mixed mergers taking effect at this session's start, `now` and
    `before` the resolver then and at the previous start: a holding becomes the new
    instrument's shares (`_mergers.merge_for_shares`), and the name's live orders are
    `CANCELLED(merged)`. One first known after its effective session books the holding at
    that session's start, the run's first holding where that is before the run, its fraction
    at the last price before it (5.3.3a (10); #1084 Decisions, 12, 16); where the name was
    traded since, it stops with E18, as a cash merger does (Decisions, 11). A mixed merger's cash
    owed by a short holding stops with E18, a short's obligation at an exit being M4's."""
    events: list[OrderEvent] = []
    for chain_id, r in _dividends.taking_effect(now, before, _mergers.SHARE_KINDS):
        i = session.instruments.index(r.instrument_id)  # in effect: in the block, dated
        effective = r.ts_effective or now.ts_open
        late = None  # on time: a fraction is paid at the previous session's price
        if effective <= before.ts_open:  # learned late: the holding at its start
            # before the run, its first holding (#1084 Decisions, 16; #1083 Decisions, 9)
            then = _held_at_ex(session, effective)
            if then is None:  # the `Feed` gives every start, and the one before the run
                raise AssertionError(f"{chain_id}: no holding of its effective start given")
            if int(then[i]) != held[i]:
                raise _delistings.not_built(
                    session, "corporate_actions", f"{r.kind} {chain_id}", r.instrument_id,
                    f"a held {r.kind} read after its effective session, traded since,",
                    "5.3.3a (10) books the holding at its start, and the shares traded since"
                    " have no new shares to take", "5.6.12", ticket=None)  # fmt: skip
            late = effective
        if held[i] < 0 and r.kind == "mixed_merger":
            raise _delistings.not_built(
                session, "corporate_actions", f"{r.kind} {chain_id}", r.instrument_id,
                f"a held {r.kind} of a short holding", "a short owes the merger's cash per"
                " share, an obligation at an exit the engine does not book yet", "5.6.12",
                ticket=None)  # fmt: skip
        if held[i]:
            state = _mergers.merge_for_shares(state, session, i, chain_id, r,
                                              config.decimal_ratio, late)  # fmt: skip
        state, cancelled = _cancel_orders(state, i, "merged")
        events += cancelled
    return state, events


#: 4.6's unsupported events (5.6.12's policy `unsupported`).
_UNSUPPORTED = ("exchange_offer", "other")
#: 5.6.12's mergers: the old name does not exist after the effective session's start.
_MERGERS = ("cash_merger", *_mergers.SHARE_KINDS)
#: 4.6's events of no accounting effect: only the event is recorded.
_NO_EFFECT = ("name_change", "par_change")


def _rights_issues(state: AccountState, session: SessionInputs, held: _state.I64,
                   config: SimConfig, now: ActionsAt,
                   before: ActionsAt) -> AccountState:  # fmt: skip
    """5.6.12's rights offerings and unsupported events taking effect at this session's start
    on a holding, the one of its effective start where it was first known after (5.3.3a
    (10)). A rights offering: under `rights = "lapse"` a `rights_lapsed` row each
    (`_rights.lapse`), under `"fail"` E12; a short holding stops with E18, a short's
    obligation for the rights being M4's. An `exchange_offer` or `other`: under
    `unsupported = "fail"` E12, under `"cash_at_adjustment"` its cash (`_rights.approximate`),
    as for a spin-off without `new_instrument_id` or `ratio_new_per_old`; one with both gives
    the new instrument's shares (`_mergers.spin_off`; #1084 Decisions, 17 to 19)."""
    kinds = ("rights_issue", "spinoff", *_UNSUPPORTED)
    for chain_id, r in _dividends.taking_effect(now, before, kinds):
        i = session.instruments.index(r.instrument_id)  # in effect: in the block, dated
        effective = r.ts_effective or now.ts_open
        late = effective if effective <= before.ts_open else None
        then = held if late is None else _held_at_ex(session, effective)
        if then is None:  # the `Feed` gives every start, and the one before the run
            raise AssertionError(f"{chain_id}: no holding of its effective start given")
        q, effects = int(then[i]), r.effects
        bare = r.kind == "spinoff" and None in (effects.new_instrument_id,
                                                effects.ratio_new_per_old)  # fmt: skip
        if q and (r.kind in _UNSUPPORTED or bare):
            if config.unsupported is UnsupportedPolicy.FAIL:
                why = ("a spinoff without new_instrument_id or ratio_new_per_old gives no"
                       " shares the engine can count" if bare else
                       "the engine cannot tell what the holding becomes")  # fmt: skip
                raise _rights.unsupported(
                    session, i, chain_id, r, q, why, "[corporate_actions] unsupported ="
                    " 'cash_at_adjustment' (recorded), or exclude the security from the"
                    " universe before it")  # fmt: skip
            state = _rights.approximate(state, session, i, chain_id, r, q, late)
            continue
        if r.kind == "spinoff":
            if q:
                state = _mergers.spin_off(state, session, i, chain_id, r, q,
                                          config.decimal_ratio)  # fmt: skip
            continue
        if q < 0:
            raise _delistings.not_built(
                session, "corporate_actions", f"rights_issue {chain_id}", r.instrument_id,
                "a held rights_issue of a short holding", "a short owes the rights to its"
                " lender, an obligation the engine does not book yet", "5.6.12",
                ticket=None)  # fmt: skip
        if q and config.rights is RightsPolicy.FAIL:
            raise _rights.unsupported(
                session, i, chain_id, r, q, "[corporate_actions] rights = 'fail' stops on a"
                " held rights offering", "[corporate_actions] rights = 'lapse' (recorded), or"
                " exclude the security from the universe before it")  # fmt: skip
        if q:
            state = _rights.lapse(state, session, i, chain_id, r, q, late)
    return state


def _waited(state: AccountState, session: SessionInputs, held: _state.I64, i: int,
            ex: dt.datetime) -> list[Resolution]:  # fmt: skip
    """The share events of instrument `i` that took effect before `ex`, wait for their terms
    and found the name held, or perhaps held, when they took effect."""
    now = session.actions
    chains = () if now is None else now.actions.chains.values()
    return [r for r in chains if r.kind in _ratios.SPLIT_TYPE and r.effective
            and r.terms_pending and r.ts_effective is not None and r.ts_effective < ex
            and r.instrument_id == session.instruments[i]
            and _held_through(state, session, held, i, r.ts_effective) is not False]  # fmt: skip


def _only_split(session: SessionInputs, chain_id: str, i: int, effective: dt.datetime,
                ex: dt.datetime, counted: set[str]) -> None:  # fmt: skip
    """Stops where another share event of instrument `i` before `ex` took effect since
    `chain_id`'s did, or was not yet in the account then: the holding it found is not in the
    shares the dividend's quantity is computed from. Not for one in `counted`, whose shares
    the dividend's holding counts with nothing traded since (#969 Decisions, 5)."""
    now = session.actions
    for s in () if now is None else now.actions.chains.values():
        other = s.kind in _ratios.SPLIT_TYPE and s.instrument_id == session.instruments[i]
        if not (other and s.chain_id not in {chain_id, *counted} and s.effective
                and s.ts_effective):  # fmt: skip
            continue
        later = s.terms_pending or (s.ts_terms is not None and s.ts_terms > effective)
        if s.ts_effective < ex and (s.ts_effective >= effective or later):
            raise NotImplementedError("a cash dividend after two share events, one of them"
                                      " waiting for its terms or applied late")  # fmt: skip


def _counted(session: SessionInputs, i: int, qty: int, first: int, then: int,
             config: SimConfig) -> set[str]:  # fmt: skip
    """The share events whose shares a dividend ex today counts since a waiting split took
    effect at `first`, where nothing was traded since, `qty` held before (a); none where that
    is not so. No ratio of the waiting split is read: whether the run stops does not hang on
    it."""
    try:
        _actions.kept_since(session, i, qty, first, then, None, config.decimal_ratio)
    except NotImplementedError:
        return set()
    return _actions.counted_between(session, i, first, session.session)


def _turns_out(session: SessionInputs, split: Resolution, qty: int, then: int,
               counted: set[str], config: SimConfig) -> int:  # fmt: skip
    """The shares a dividend on `qty` is on once the waiting `split` is applied, by its ratio
    after the fact, which only the report reads; `qty` where that gives none. Where `qty`
    counts another event's shares, `counted`, nothing traded since, `then` goes through
    them and the split as they took effect (#969 Decisions, 5 and 8). Nothing after the
    fact stops the run: it stops, if it does, when the ratio is published."""
    after = session.after_the_fact
    last = None if after is None else after.chains.get(split.chain_id)
    if last is None or not last.effective or last.kind not in _ratios.SPLIT_TYPE:
        return qty
    try:
        ratio = _actions.exact_ratio(last, config.decimal_ratio)
        if ratio is None:
            return qty
        if not counted or session.actions is None or split.ts_effective is None:
            return _dividends.shares_after(qty, then, ratio)
        events = [(split.ts_effective, ratio)]
        for s in (session.actions.actions.chains[chain_id] for chain_id in sorted(counted)):
            exact = _actions.exact_ratio(s, config.decimal_ratio)
            if s.ts_effective is None or exact is None:
                return qty
            events.append((s.ts_effective, exact))
        return _actions.in_effective_order(then, events)[0]
    except (NotImplementedError, AccountingDataError):
        return qty


def _on_split_shares(state: AccountState, session: SessionInputs, due: _actions.Due,
                     then: int, withholding: object = None) -> AccountState:  # fmt: skip
    """A share event applied late to a name held, `then`, when it took effect: a cash dividend
    gone ex since is on the shares after it (5.6.11, #915 Decisions, 3). One whose amount
    waits has its entitlement resized; one booked on the shares before is corrected on the
    shares after (5.3.3a (7); #1083, which replaces #915 Decision 12's E18)."""
    now, before, i = session.actions, session.before, due.instrument_idx
    if now is None or before is None:
        return state
    for chain_id, r in now.actions.chains.items():
        since = r.ts_effective is not None and due.ts_effective < r.ts_effective <= now.ts_open
        mine = r.kind in _dividends.CASH_KINDS and r.instrument_id == session.instruments[i]
        if not (mine and r.effective and since and r.ts_effective):
            continue
        if not _dividends._in_effect(before.actions.chains.get(chain_id), before):
            if r.ts_effective > before.ts_open:  # ex today: booked on the shares after
                continue  # the split, by `_book_dividends` (#969 Decisions, 3)
            at_ex = _held_at(session, r.ts_effective)[1]
            if at_ex is None or not at_ex[i]:
                raise NotImplementedError("a late share event with a cash dividend's ex-date"
                                          " since: the shares its amount is per")  # fmt: skip
            continue  # first read late on a held name: `_book_dividends` stops on it
        first = _held_at(session, due.ts_effective)[0]
        ex, at_ex = _held_at(session, r.ts_effective)
        if at_ex is None:
            raise NotImplementedError("a late share event with a cash dividend's ex-date"
                                      " since: the shares its amount is per")  # fmt: skip
        # `kept_since` then stops the run on a trade since, or a fraction (#969 Decisions, 5)
        counted = _actions.counted_between(session, i, first, ex)
        _only_split(session, due.chain_id, i, due.ts_effective, r.ts_effective, counted)
        then_or_all = None if counted else then
        resized = _dividends.resize(state, chain_id, then_or_all, due.ratio, session)
        if resized is None:  # booked: corrected on the shares after (5.3.3a (7), #1083)
            resized = _corrections.resplit(state, chain_id, then_or_all, due.ratio, session,
                                           withholding)  # fmt: skip
        if resized is None:
            raise NotImplementedError("a late share event with a cash dividend's ex-date"
                                      " since, on shares not booked")  # fmt: skip
        state = resized
    return state


#: The E18s of a held cash dividend first in effect after its ex-date where the spec has no
#: rule (#1083): (what, why, clause, gap), the gap ending `more`.
_LATER_IN_EFFECT = (
    "a cash dividend still announced at its ex-date and in effect only later",
    "5.3.3a (3) gives it no effect at its ex-date, and (10) books only a dividend whose first"
    " version is known after it, so booking a holding would be a number the spec does not have",
    "5.3.3a (3) and (10)",
    "the spec gives no holding for a dividend announced at its ex-date and in effect after it",
)
_AFTER_A_LATE_SHARE_EVENT = (
    "a cash dividend first known after its ex-date, after a share event applied late",
    "the holdings kept at the ex-date's start count the shares before a share event that took"
    " effect by then and was applied later, and booking on them would be a number the spec"
    " does not have",
    "5.3.3a (6) and (10)",
    "the spec does not say which shares a dividend learned late is on when a share event"
    " before its ex-date was applied late too",
)


def _held_at_ex(session: SessionInputs, ex: dt.datetime) -> _state.I64 | None:
    """The holdings at the start of the session `ex` took effect in; one before the starts a
    run keeps is the run's first holding (`SessionInputs.held_at_starts`: "before the run, its
    first holding"). None where the loop is given no start that says."""
    then = _held_at(session, ex)[1]
    if then is None and session.held_at_starts:
        _, ts, qty = min(session.held_at_starts, key=lambda start: start[0])
        if ex <= ts:
            return qty
    return then


def _late_share_event(session: SessionInputs, i: int, ex: dt.datetime) -> bool:
    """A share event of instrument `i` on or before `ex` learned after it took effect, or its
    terms out after `ex`: the holdings kept at the starts may count the shares before it."""
    chains = () if session.actions is None else session.actions.actions.chains.values()
    return any(s.kind not in _dividends.CASH_KINDS and s.effective
               and s.instrument_id == session.instruments[i] and s.ts_effective is not None
               and s.ts_effective <= ex and (s.late_discovered or s.terms_pending
                                             or (s.ts_terms is not None and s.ts_terms > ex))
               for s in chains)  # fmt: skip


def _dividend_since(session: SessionInputs, i: int, effective: dt.datetime) -> bool:
    """A cash distribution of instrument `i` with its ex-date after `effective`, by now."""
    now = session.actions
    chains = () if now is None else now.actions.chains.values()
    return any(r.kind in _dividends.CASH_KINDS and r.instrument_id == session.instruments[i]
               and r.effective and r.ts_effective is not None and now is not None
               and effective < r.ts_effective <= now.ts_open for r in chains)  # fmt: skip


def _book_dividends(state: AccountState, session: SessionInputs, held: _state.I64,
                    ex_today: _state.I64, paying: list[tuple[str, Resolution]],
                    config: SimConfig) -> AccountState:  # fmt: skip
    """The cash dividends that take effect (5.6.11); one ex today on `ex_today`, `held`, the
    holdings before (a), with the share events applied late today (#969 Decisions, 3). One
    first read after its effective session stops if the name was held at that session's start,
    or may have been: not where nothing is held and no order of the name was ever placed. With
    E18 where it was held and its first version was known after it (5.3.3a (10), #901)."""
    for chain_id, r in paying:
        if r.instrument_id not in session.instruments:
            raise AssertionError(f"{chain_id}: {r.instrument_id} is not in the market block")
        i = session.instruments.index(r.instrument_id)
        if session.before is None or r.ts_effective is None:  # `taking_effect` read both
            raise AssertionError(f"{chain_id}: a dividend without its effective time")
        if r.ts_effective <= session.before.ts_open:
            then = _held_at_ex(session, r.ts_effective)
            if then is None:  # only where the loop is not given the starts a run keeps
                if _held_through(state, session, held, i, r.ts_effective) is not False:
                    raise NotImplementedError("a cash dividend read after its ex-date,"
                                              " without the holdings at its start")  # fmt: skip
                continue
            if not then[i]:
                continue  # not held at the ex-date's start: nothing to book
            if not r.late_discovered:  # known in time, in effect only later: 5.3.3a (3)
                raise _dividends.no_rule(r, session, *_LATER_IN_EFFECT)
            if _late_share_event(session, i, r.ts_effective):
                raise _dividends.no_rule(r, session, *_AFTER_A_LATE_SHARE_EVENT)
            qty = int(then[i])  # 5.3.3a (10): the holding of the ex-date, not of today
            if r.terms_pending:
                state = _dividends.entitle(state, r, i, qty, session, config.withholding)
                continue
            known = None if session.actions is None else _dividends._public_at(
                r, session.actions)  # fmt: skip
            state = _dividends.book(state, r, i, qty, session, config.withholding, known)
        elif splits := _waited(state, session, held, i, r.ts_effective):
            if len(splits) > 1:
                raise NotImplementedError("a cash dividend after two splits waiting for their"
                                          " terms")  # fmt: skip
            qty = int(ex_today[i])  # 0 too: shares sold before the ratio is out may be owed more
            effective = splits[0].ts_effective or r.ts_effective
            first, then = _held_at(session, effective)
            counted = set() if then is None else _counted(session, i, int(held[i]), first,
                                                          int(then[i]), config)  # fmt: skip
            _only_split(session, splits[0].chain_id, i, effective, r.ts_effective, counted)
            if then is None:
                raise NotImplementedError("a cash dividend after a waiting split, without the"
                                          " holding at the split's effective session")  # fmt: skip
            turns_out = _turns_out(session, splits[0], qty, int(then[i]), counted, config)
            state = _dividends.entitle(state, r, i, qty, session, config.withholding, turns_out)
        elif ex_today[i] and r.terms_pending:
            state = _dividends.entitle(state, r, i, int(ex_today[i]), session, config.withholding)
        elif ex_today[i]:  # public with the later of its terms and a split's (#915, 10)
            known = None if session.actions is None else _dividends._public_at(r, session.actions)
            state = _dividends.book(state, r, i, int(ex_today[i]), session, config.withholding,
                                    known)  # fmt: skip
    return state


def _gone(session: SessionInputs) -> set[int]:
    """The names that do not exist in this session (5.6.2): past their terminal session
    (5.6.13), or merged, for cash, shares or both, at an earlier session's start (5.6.12;
    this one's is the merger passes'), with or without a delisting row naming the merger."""
    gone = {i for i, x, _ in _delistings._exits(session) if x < session.session}
    now, before = session.actions, session.before
    if now is None or before is None:
        return gone
    for chain_id, r in now.actions.chains.items():
        was = before.actions.chains.get(chain_id)
        if r.kind in _MERGERS and _dividends._in_effect(r, now) and (
                _dividends._in_effect(was, before)):  # fmt: skip
            if r.instrument_id not in session.instruments:
                raise AssertionError(f"{chain_id}: {r.instrument_id} is not in the market block")
            gone.add(session.instruments.index(r.instrument_id))
    return gone


def _reject_gone(state: AccountState, session: SessionInputs) -> Made:
    """An order due this session for a name gone from it is `REJECTED(no_instrument)`, before
    it is accepted: a decision after a cash merger or a delisting, while the data may still
    have a bar of the name (#916's note), or one for a name with no bar in the session, before
    its listing or after it left (#1086 Decisions, 2)."""
    gone, events = _gone(session), []
    if session.obs_status is not None:
        gone |= set(np.flatnonzero(session.obs_status == -1).tolist())
    for row in _rows(state, Status.NEW):
        due = state.order_eligible_from_session[row] <= session.session
        if due and int(state.order_instrument_idx[row]) in gone:
            state, event = o.end(state, row, Status.REJECTED, "no_instrument")
            events.append(event)
    return state, events


def _leave(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """5.6.3 (1)(d): for each name whose terminal session this is, held or not, its live
    orders are `CANCELLED(delisted)`; a holding of it is then `_delistings.settle`'s."""
    _delistings.stop_left(state, session)
    rule = TerminalRule(config.delisting_policy, config.unknown_inclusion)
    events: list[OrderEvent] = []
    for i, row in _delistings.leaving(session):
        # an exit a merger handles: its orders `merged`, as the merger's own pass cancels them
        merged = row.get("handled_by_event_id") is not None
        state, cancelled = _cancel_orders(state, i, "merged" if merged else "delisted")
        events += cancelled
        state = _delistings.settle(state, session, i, row, rule, config.decimal_ratio)
    return state, events


def _session_start(state: AccountState, session: SessionInputs, config: SimConfig,
                   entries: list[Event] | None = None) -> Made:  # fmt: skip
    """(0) the accrual, which books nothing in M1b (#901); then an order is `ACCEPTED` at the
    start of its `eligible_from_session`. New stock-dividend shares whose pay date's session
    this is become sellable (5.6.10), and (a) the share events that take effect convert the
    holdings and rebase their orders, a capital reduction's cash a receivable, as is a cash
    dividend on the holding at the previous close, or an entitlement while its amount is
    unknown; (b) the entitlements whose amount is public become receivables; (c) the
    receivables whose pay session this is are paid; (d) the names whose terminal session
    this is leave (`_leave`). A `cash_merger` that takes effect is read at (a)
    (`_cash_mergers`). Into `entries` go the money (a) and (b) book, one event a bridge line
    it feeds, and a `terminal` where (d) removes a holding."""
    money, rows = _money(state), len(state.journal_kind)
    state = _actions.unlock(state, session.session)
    held = state.qty  # at the previous close: a conversion below makes new arrays
    ex_today = held.copy()  # what a dividend ex today is on
    events: list[OrderEvent] = []
    found: list[_actions.Due] = []
    paying: list[tuple[str, Resolution]] = []
    opened_us = 0  # the session's start, when a receivable's amount is known by
    if session.actions is not None:
        opened_us = (session.actions.ts_open - _EPOCH) // dt.timedelta(microseconds=1)
        if session.before is None:
            raise AssertionError("the resolver at a session's start without the one before it")
        read = (session.actions, session.before, session.instruments, state.qty)
        found, others = _actions.due_events(*read, config.decimal_ratio)
        followed = state.booked_event_chain_id.to_pylist()  # in effect again: `follow`'s
        paying = [(chain_id, r) for chain_id, r in
                  _dividends.taking_effect(session.actions, session.before)
                  if chain_id not in followed]  # fmt: skip
        state, events = _cash_mergers(state, session, held)
        state, merged = _stock_mergers(state, session, held, config, session.actions,
                                       session.before)  # fmt: skip
        events += merged
        state = _rights_issues(state, session, held, config, session.actions, session.before)
        # booked by `_dividends`, `_cash_mergers`, `_stock_mergers` and `_rights_issues`
        handled = {*_dividends.CASH_KINDS, "cash_merger", *_mergers.SHARE_KINDS, "rights_issue",
                   "spinoff", *_UNSUPPORTED, *_NO_EFFECT}  # fmt: skip
        others = [other for other in others if other[1] not in handled]
        if others:  # every kind of TDS 5.6 is booked by one of the passes above
            raise AssertionError(f"{others[0][0]}: a {others[0][1]} that no pass books")
    for due in found:
        i = due.instrument_idx
        live = np.isin(state.order_status, (Status.NEW, *_WAITING))
        live &= state.order_instrument_idx == i
        if due.late:  # #914 Decisions, 19: the holding at the effective session's start
            first, then = _held_at(session, due.ts_effective)
            # a partly filled order may hold new shares' fills
            since = state.order_eligible_from_session[live] > first
            if then is None or (since | (state.order_filled_qty[live] > 0)).any():
                raise NotImplementedError("a late share event without the effective session's"
                                          " holding, or with an order decided since")  # fmt: skip
            if due.books and int(then[i]):  # its new shares or cash on that holding
                raise NotImplementedError(f"a {due.kind} applied after its effective session")
            if int(then[i]):
                state = _on_split_shares(state, session, due, int(then[i]),
                                         config.withholding)  # fmt: skip
            kept, ends = _actions.kept_since(session, i, int(state.qty[i]), first, int(then[i]),
                                             (due.ts_effective, due.ratio),
                                             config.decimal_ratio)  # fmt: skip
            price, new_terms = _actions.late_price(session, i, first, due)
            if ends is None:
                low = _actions.lowest_trade(session, i, first, int(then[i]))
                state = _actions.convert_since(
                    state, i, due.ratio, price, session.minor_unit, session=session.session,
                    then=kept, low=low, new_terms=new_terms, chain=due.first)  # fmt: skip
            elif _dividend_since(session, i, due.ts_effective):  # its shares: not decided
                raise NotImplementedError("a late share event and another share event since,"
                                          " with a fraction or cash: what was booked would"
                                          " change")  # fmt: skip
            else:
                state = _actions.convert_composed(
                    state, i, due.ratio, price, session.minor_unit, session=session.session,
                    then=int(then[i]), ends=ends, new_terms=new_terms,
                    chain=due.first)  # fmt: skip
            ex_today[i] = state.qty[i]
        else:
            if any(d.late and d.instrument_idx == i for d in found):  # at the same start
                price = _actions.close_before(session, i)
            else:
                price = _actions.previous_close(session, i)
            lock = config.bonus_shares_tradable is BonusSharesTradablePolicy.AT_PAY_DATE
            state = _actions.book_due(state, due, price, session.minor_unit,
                                      session=session.session, ts_open_us=opened_us,
                                      calendar=session.calendar, lock_new=lock,
                                      currency=session.currency)  # fmt: skip
        for row in np.flatnonzero(live).tolist():
            state, made = o.rebase(state, row, due.ratio, int(session.lot[i]))
            events += made
    state = _corrections.follow(state, session, config.withholding)
    _changed_dividends(state, session, held, config)
    state = _book_dividends(state, session, held, ex_today, paying, config)
    waits = functools.partial(_waited, state, session, held)
    state = _dividends.publish(state, session, config.withholding, waits)  # (b)
    state = _delistings.publish(state, session)  # (b), a terminal amount's
    booked, lines = _money(state) - money, _journal.lines(state, rows)
    if sum(lines.values()) != booked:  # each entry of (a) and (b) is a row
        raise AssertionError(f"session {session.session}: {booked} booked, not in its rows")
    state = _actions.pay(state, session.session)  # (c)
    staying = state.qty
    state, rejected = _reject_gone(state, session)
    state, cancelled = _leave(state, session, config)  # (d)
    events += rejected + cancelled
    if entries is not None:
        entries += [Event(line, amount) for line, amount in lines.items() if amount]
        entries += [Event("terminal")] if (state.qty != staying).any() else []
    for row in _rows(state, Status.NEW):
        if state.order_eligible_from_session[row] <= session.session:
            state, event = o.move(state, row, Status.ACCEPTED)
            events.append(event)
    return state, events


#: Why a bar without `obs_status` stops the run (E14), with the `instrument_id` and the session
#: date where the session gives them, else their positions; the one place that holds the words.
UNSTATED = "a bar an order is due on has no obs_status: instrument {i}, session {t}"
UNSTATED_FIX = "write obs_status on every row of the bars: traded, no_trade, halted or missing"
_REASON = {1: "halted", 2: "missing_bar", 3: "no_trade"}


def _blocked(code: int, at: At, session: SessionInputs, instrument: int) -> str | None:
    """The reason a due order does not fill on its instrument's bar, `None` where it fills."""
    if code == 5:
        named = session.instruments[instrument] if session.instruments else instrument
        day = session.calendar[session.session] if session.calendar else session.session
        raise SnapshotError(
            what=UNSTATED.format(i=named, t=day),
            where="dataset bars, column obs_status, the row of that instrument and session",
            why="whether a session traded is read from obs_status (5.6.5), the profile a "
                "backtest reads requires it on every row, and no fallback fills it (INV-12)",
            fix=UNSTATED_FIX,
            more="tds check PATH --level full; spec 3.2 and 5.6.5",
            layer=f"data — snapshot {session.snapshot_id} / bars / column obs_status"
                  f" / producer {session.producer}",
        )  # fmt: skip
    if code == 6:  # one not yet accepted is `_reject_gone`'s; one accepted leaves by 5.6.13
        raise NotImplementedError("an accepted order of a name with no bar this session, which"
                                  " no delisting row cancels: 5.6.13")  # fmt: skip
    if code == 4:  # a state's reason comes before a price's (#1086 Decisions, 1)
        return "no_open" if at is At.OPEN else "close_not_positive"
    return _REASON.get(code)


def _bar_codes(session: SessionInputs, price: _state.F64, config: SimConfig) -> _step.I8:
    """Per instrument, `_step.bar_block`'s code. Under `zero_volume_only` (5.6.15) the halt
    rule is off: a volume of 0 is `no_trade`; a bar that gives neither a price nor a volume is
    `missing_bar`, or `halted` where its row is marked so; a priced bar fills whatever its
    state. The day's halt flag is not read. A volume above 0 without a price stays code 4."""
    n = len(price)
    status = np.zeros(n, np.int8) if session.obs_status is None else session.obs_status
    if config.tradability_rules == "on":
        halted = session.halted_full_day
        flags = np.zeros(n, np.bool_) if halted is None else halted
        return _step.bar_block(status, flags, price)
    volume = session.volume
    if volume is None:
        raise AssertionError(f"session {session.session}: zero_volume_only without volumes")
    unpriced = ~(np.isfinite(price) & (price > 0))
    # a bar with a close and no open gives a price: in the open phase it stays code 4
    neither = unpriced & ~(session.close_price > 0) & np.isnan(volume)
    states = [volume == 0, neither & (status == 2), neither, unpriced]  # 2: `halted`
    return np.select(states, [3, 1, 2, 4], 0).astype(np.int8)


def _limit_codes(state: AccountState, session: SessionInputs, config: SimConfig, at: At,
                 price: _state.F64) -> _step.I8:  # fmt: skip
    """Per order, `_step.limit_block`'s code: all 0 where the session has no limit rule (a
    pack without `price_limits`) or the `zipline` preset turns it off (5.6.15). A session of
    liquidation trading has no limit rule, its lock flags included."""
    limits = session.limits
    if limits is None or config.tradability_rules != "on":
        return np.zeros(len(state.order_seq), np.int8)
    free = limits.liquidation_trading
    up, down = _step.limit_prices(limits.up_price, limits.down_price, limits.ratio,
                                  limits.reference, limits.previous_close, limits.pack_ratio,
                                  free)  # fmt: skip
    locked_up, locked_down = (np.where(free, 0, f).astype(np.int8)
                              for f in (limits.locked_up, limits.locked_down))  # fmt: skip
    return _step.limit_block(state.order_side, state.order_instrument_idx, price, up, down,
                             locked_up, locked_down, at, config.kr_limit_tolerance)  # fmt: skip


#: `_step.limit_block`'s codes as 5.6.2's reasons, and the close's that `limit_close_blocks`
#: counts (5.6.5).
_LIMIT = {1: "limit_up", 2: "limit_down", 3: "limit_up", 4: "limit_down"}


def _cost_rates(config: SimConfig, side: _state.I8, of: _state.I32,
                session: SessionInputs) -> _state.F64 | None:  # fmt: skip
    """Each order's rates of 5.6.8 in bp, a row per order and the columns `bps`, `tax` and
    `other`: the user's `bps` value for the run's market (`buy` for a buy or a cover, `sell`
    for a sale) under that profile, and the session's verified statutory rows of the order's
    instrument and side while `statutory` is on (`realistic` stops before the run). `None`
    where neither charges anything."""
    buying = (side == Side.BUY) | (side == Side.BUY_TO_COVER)
    rates: _state.F64 = np.zeros((len(side), 3))
    if config.cost_profile is CostProfilePolicy.BPS:
        given = config.bps if isinstance(config.bps, dict) else {}
        rates[:, 0] = np.where(buying, float(given["buy"]), float(given["sell"]))
    if config.statutory and session.statutory_bps is not None:
        cells = session.statutory_bps[of]
        for col, part in ((1, "tax"), (2, "other")):
            buy, sell = (STATUTORY.index((s, part)) for s in ("buy", "sell"))
            rates[:, col] = np.where(buying, cells[:, buy], cells[:, sell])
    if config.cost_profile is not CostProfilePolicy.BPS and not rates.any():
        return None
    return rates


def _fills(at: At) -> Callable[[AccountState, SessionInputs, SimConfig], Made]:
    """`open` or `close_fill`: the market orders of that phase, each at the phase's raw price
    x (1 +/- `slippage_bps` / 1e4), a buy or a cover + and a sale - (5.6.15). With
    `cash_negative_allowed` a buy is not cut to the cash."""

    def run(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
        price = session.open_price if at is At.OPEN else session.close_price
        n, of = len(price), state.order_instrument_idx
        block = _bar_codes(session, price, config)
        cells = (state.order_status, state.order_type, state.order_at,
                 state.order_eligible_from_session, state.order_remaining_qty, of)  # fmt: skip
        due = _step.fillable(*cells, np.ones(n), session.session, at) > 0
        qty = _step.fillable(*cells, np.where(block == 0, price, np.nan), session.session, at)
        limited = _limit_codes(state, session, config, at, price)
        qty = np.where(limited > 0, 0, qty)  # a buy so blocked takes no share of the cash
        liquidation = None if session.limits is None else session.limits.liquidation_trading
        side, unit = state.order_side, session.minor_unit
        order = _step.fill_order(side, state.order_purpose, of)
        # The opening auction's volume caps an open-phase fill alone; a null cell of a
        # package that gives the column keeps the session's term, and its fill is counted
        # (5.6.6, #1154). The preset's same-bar cap and `"prior"` read neither.
        given = session.open_auction_volume if at is At.OPEN else None
        auction = np.full(n, np.nan) if given is None else given
        reads = (given is not None and config.capacity_basis == "lagged_adv"
                 and config.volume_cap is VolumeCapPolicy.SESSION)  # fmt: skip
        qty, capped = _capped(qty, state, session, config, order, auction)  # before the cash
        buys, bought = (side == Side.BUY) & (qty > 0), None
        slip = config.slippage_bps / 1e4
        dearer, cheaper = price * (1 + slip), price * (1 - slip)
        rates, events = _cost_rates(config, side, of, session), []
        per_share = config.cost_profile == PRESET_COSTS
        for row in (int(r) for r in order if due[r]):
            seq, i = int(state.order_seq[row]), int(of[row])
            why, counted = _blocked(int(block[i]), at, session, i), None
            if why is None and limited[row]:  # the bar's reasons first (#1086 Decisions, 1)
                why = _LIMIT[int(limited[row])]
                counted = "limit_close_blocks" if limited[row] > 2 else None
            if why is None and capped[row] == 3:  # no ADV or no volume to cap it by (5.6.6)
                why = _step.CAP_REASONS[3]
            if why is not None:  # 0 filled, and the order carries over (5.6.5)
                waits = Status(int(state.order_status[row]))
                left = int(state.order_remaining_qty[row])  # what carries over (#914, 21)
                events.append(OrderEvent(seq, "blocked", why, left, waits,
                                         quantities=o.quantities(state, row),
                                         counted=counted))  # fmt: skip
                continue
            fills, over = int(qty[row]), 0
            if side[row] == Side.SELL and fills > state.sellable_qty[i]:  # locked new shares
                fills = int(state.sellable_qty[i])  # #914 Decisions, 21; 5.6.2, 5.6.7
                over = int(qty[row]) - fills
                if fills % int(session.lot[i]):
                    raise NotImplementedError("a sellable quantity that is no whole lot")
            paid = dearer if side[row] in (Side.BUY, Side.BUY_TO_COVER) else cheaper
            if buys[row] and not config.cash_negative_allowed:  # 5.6.7: within the cash left
                if bought is None:
                    if state.cash_minor < 0:
                        raise NotImplementedError("a buy with cash below 0: blocked(collateral)")
                    bought = qty.copy()
                    at_cost, lots = dearer[of[buys]], session.lot[of[buys]]
                    charged = _step.NO_COST if rates is None else rates[buys]
                    bought[buys] = _step.allocate(qty[buys], at_cost, lots, of[buys],
                                                  state.cash_minor, unit, charged)  # fmt: skip
                fills = int(bought[row])
            entry = int(_step.cash_amounts(side[[row]], np.array([fills]), paid[[i]], unit)[0])
            notional, (b, tax, other) = fills * float(paid[i]), (0.0, 0.0, 0.0)
            if rates is not None:
                b, tax, other = (float(x) for x in rates[row])
            cost = _costs.bps(notional, b) + _costs.statutory(notional, tax, other)
            if per_share and fills:  # the preset's commission (5.6.15, #1085 Decision 15)
                cost = cost + _costs.per_share(fills, PER_SHARE["per"], PER_SHARE["minimum"])
            costs = cost.minor(unit)
            left, short = _state.book(state.cash_minor, entry - sum(costs.values()))
            if short and not config.cash_negative_allowed:
                raise NotImplementedError("a cover beyond the cash: its allocation of 5.6.7")
            if fills:
                state, event = o.fill(state, row, fills)
                state = dataclasses.replace(state, cash_minor=left)
                event = dataclasses.replace(
                    event, price=float(paid[i]), cash_minor=entry,
                    costs=() if rates is None and not per_share else tuple(costs.items()),
                    cost_unrounded=cost.unrounded * 10.0**unit,
                    # the cap's term where it bound this fill's quantity, not the cash or the
                    # sellable quantity below it (5.6.6; #1087 Decisions, 3)
                    capacity_bound_reason=(_step.CAP_REASONS.get(int(capped[row]))
                                           if fills == qty[row] else None),
                    open_auction_null=reads and bool(np.isnan(auction[i])),
                )  # fmt: skip
                if liquidation is not None and liquidation[i]:  # 5.6.5's count
                    event = dataclasses.replace(event, counted="liquidation_trading_fills")
                events.append(event)
            if over and not capped[row]:  # the part above `sellable_qty` carries over, as one
                still = Status(int(state.order_status[row]))  # `blocked` event
                events.append(OrderEvent(seq, "blocked", "not_sellable", over, still,
                                         quantities=o.quantities(state, row)))  # fmt: skip
            elif not over and fills < qty[row]:  # the part not bought is cancelled
                gone = int(qty[row]) - fills
                state, event = o.qty_cancelled(state, row, gone, "insufficient_cash")
                events.append(dataclasses.replace(event, price=float(paid[i])))
            elif capped[row]:  # what the cap held back carries over (5.6.6, INV-18), the part
                # above `sellable_qty` with it, under the cap's one reason (#1087, 2026-12-09)
                still = Status(int(state.order_status[row]))
                left = int(state.order_remaining_qty[row])
                events.append(OrderEvent(seq, "blocked", "capacity", left, still,
                                         quantities=o.quantities(state, row)))  # fmt: skip
        return state, events

    return run


def _capped(qty: _state.I64, state: AccountState, session: SessionInputs, config: SimConfig,
            order: _state.I64, auction: _state.F64) -> tuple[_state.I64, _state.I8]:  # fmt: skip
    """`qty` within the session's volume cap of 5.6.6 (`_step.volume_cap`, `auction` the
    opening auction's volume of an open-phase fill, NaN where none is read), and each order's
    reason code, all 0 where no cap applies: the `zipline` preset's same-bar cap (5.6.15) is
    `_step.bar_cap`, taken in the order the orders were placed (`order_seq`), and a session
    given without its ADV, or under the preset without its volume, is one the run did not ask
    the cap of (a run reads the volume, and the feed gives the ADV with it; E18 where the
    market has none, 4.5). The cap is shared within the phase; a session whose orders fill at
    both the open and the close would share it across the two, which this version does not
    do."""
    none = np.zeros(len(qty), np.int8)
    adv, counted, volume = session.adv, session.adv_sessions, session.volume
    if config.capacity_basis == "same_bar_volume" and volume is not None:
        placed = np.argsort(state.order_seq, kind="stable").astype(np.int64)
        return _step.bar_cap(qty, state.order_instrument_idx, placed, volume,
                             config.max_participation)  # fmt: skip
    if config.capacity_basis != "lagged_adv" or adv is None or counted is None or volume is None:
        return qty, none
    waiting = np.isin(state.order_status, (Status.ACCEPTED, Status.PARTIALLY_FILLED))
    if len(np.unique(state.order_at[waiting & (state.order_type == OrderType.MARKET)])) > 1:
        raise NotImplementedError("orders at the open and at the close in one session share"
                                  " one volume cap (5.6.6)")  # fmt: skip
    return _step.volume_cap(qty, state.order_side, state.order_instrument_idx, order,
                            adv, counted, volume, session.lot,
                            config.max_participation, config.max_bar_participation,
                            config.adv_min_obs, auction, config.max_open_auction_participation,
                            _step.PRIOR_CAP if config.volume_cap is VolumeCapPolicy.PRIOR
                            else _step.SESSION_CAP)  # fmt: skip


def _intraday(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """Limit, stop and stop_limit orders by the H/L rules: none exists before T3.6, and no
    exit order, which the other phases would pass over."""
    live = np.isin(state.order_status, (Status.NEW, *_WAITING))
    other = (state.order_type != OrderType.MARKET) | (state.order_purpose != Purpose.REBALANCE)
    if (live & other).any():
        raise NotImplementedError("limit, stop and exit orders: T3.6")
    return state, []


def _ruin(state: AccountState, session: SessionInputs) -> Made:
    """5.6.7's check of a long-only sleeve: ruined where its `decision_value` is 0 or less and
    nothing is still owed to it, no receivable, one of 0 included (#919 Decisions, 26; a
    payable is not owed to it), and no entitlement, of unknown amount too. Not undone. Its
    rebalance orders still waiting are `CANCELLED(ruined)`. A sleeve with shorts: T4.15a."""
    if state.ruined or value_minor(state, session) > 0:
        return state, []
    if (state.receivable_amount_minor >= 0).any() or len(state.entitlement_qty):
        return state, []
    events = []
    for row in _rows(state, Status.NEW, *_WAITING):
        state, event = o.end(state, row, Status.CANCELLED, "ruined")
        events.append(event)
    return dataclasses.replace(state, ruined=True, ruined_session=session.session), events


def _close_mark(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """The ruin check, then the expiry (5.6.3 (6)): what remains of a day order is `EXPIRED`;
    a rebalance GTC order is one session older and `EXPIRED` on reaching its
    `max_age_sessions`. The valuation is `value_minor`; the trailing basis is not here."""
    state, events = _ruin(state, session)
    waiting = _rows(state, *_WAITING)
    age = state.order_age_sessions.copy()
    age[waiting] += state.order_tif[waiting] == Tif.GTC
    state = dataclasses.replace(state, order_age_sessions=age)
    for row in waiting:
        oldest = int(state.order_max_age_sessions[row])
        day = state.order_tif[row] == Tif.DAY
        if day or 0 <= oldest <= age[row]:
            state, event = o.end(state, row, Status.EXPIRED, "day_end" if day else "max_age")
            events.append(event)
    return state, events


def _decision(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """With a target: the ruin check again, and a ruined sleeve's decision is skipped,
    `order_suppressed(ruined)`; else the remaining rebalance orders are `CANCELLED(replaced)`,
    and the order intents of 5.6.7 join the table, sized with V and the valuation prices of
    this session, less those the small-order filter and the band do not make,
    `order_suppressed(small|band)` of their name. A V of 0 or less that is not ruin makes
    every target 0 (#919 Decisions, 24): full exits, which neither filters."""
    if session.weight is None:
        return state, []
    if config.order_type is not OrderTypePolicy.MARKET or (session.weight < 0).any():
        raise NotImplementedError("limit orders and short targets")
    state, events = _ruin(state, session)
    if state.ruined:  # the decision's event, of no order
        skipped = o.OrderEvent(o.NO_ORDER, "order_suppressed", "ruined", 0, Status.CANCELLED)
        return state, [*events, skipped]
    value = value_minor(state, session)
    for row in _rows(state, Status.NEW, *_WAITING):
        state, event = o.end(state, row, Status.CANCELLED, "replaced")
        events.append(event)
    if value <= 0:
        target = np.zeros(len(state.qty), np.int64)
    elif config.sizing_rounding == "trunc_toward_zero":
        target = truncated_shares(session.weight, value, session.mark, state.qty,
                                  session.minor_unit, config.cost_reserve_bps)  # fmt: skip
    else:
        target = target_shares(session.weight, value, session.mark, session.lot,
                               session.minor_unit, config.cost_reserve_bps)  # fmt: skip
    if value > 0:  # 5.6.7's filter: the intents it does not make, of one name each
        target, cut = filtered(
            target, state.qty, session.weight, value, session.mark, session.lot,
            session.minor_unit, min_value=config.min_trade_value,
            min_weight=config.min_trade_weight, band=config.rebalance_band,
            to_edge=config.band_mode is BandModePolicy.EDGE,
            cost_reserve_bps=config.cost_reserve_bps)  # fmt: skip
        events += [o.OrderEvent(o.NO_ORDER, "order_suppressed", why, 0, Status.CANCELLED,
                                instrument_idx=i) for i, why in cut]  # fmt: skip
    oldest = -1 if config.max_age_sessions is None else config.max_age_sessions
    state = place(state, target, session.mark, session.session + 1, at=At[config.at.name],
                  tif=Tif[config.tif.upper()], max_age_sessions=oldest)  # fmt: skip
    return state, events


def _session_end(state: AccountState, session: SessionInputs, config: SimConfig) -> Made:
    """The state is recorded: a candidate point for a checkpoint (T3.3's `dump`)."""
    return state, []


#: 5.6.3: `session_start < open < intraday < close_fill < close_mark < decision < session_end`.
PHASES: dict[Phase, Callable[[AccountState, SessionInputs, SimConfig], Made]] = {
    Phase.SESSION_START: _session_start, Phase.OPEN: _fills(At.OPEN), Phase.INTRADAY: _intraday,
    Phase.CLOSE_FILL: _fills(At.CLOSE), Phase.CLOSE_MARK: _close_mark,
    Phase.DECISION: _decision, Phase.SESSION_END: _session_end,
}  # fmt: skip


def _valued(session: SessionInputs,
            needed: _state.Flags) -> tuple[SessionInputs, _state.I8 | None]:  # fmt: skip
    """5.6.3 (6): `session` with the valuation prices computed from its last valid closes, and
    their status, by the resolver at its start; as it came where it gives none. A name
    `needed` without a price factor stops the run."""
    if session.last_close is None:
        return session, None
    if session.last_close_open_us is None:
        raise AssertionError("the last valid closes without their sessions' starts")
    mark, status = _marks.valuation_prices(
        session.close_price, session.last_close, session.last_close_open_us, session.actions,
        session.instruments, needed)  # fmt: skip
    return dataclasses.replace(session, mark=mark), status


def _needed(state: AccountState, session: SessionInputs) -> _state.Flags:
    """The names whose price is read after `session_start`: held, with an order to fill, or in
    the decision's target."""
    needed: _state.Flags = state.qty != 0
    needed[state.order_instrument_idx[state.order_remaining_qty > 0]] = True
    if session.weight is not None:
        needed |= session.weight != 0
    return needed


@dataclasses.dataclass(frozen=True, slots=True)
class Partial:
    """A session run through phase `done` (`None`: none yet): the state then, the session's
    order events and ledger entries so far, which the session's end settles (#918 Decisions,
    8), and the state after each phase run since this session started or was resumed."""

    state: AccountState
    done: Phase | None = None
    events: tuple[tuple[Phase, OrderEvent], ...] = ()
    entries: tuple[Event, ...] = ()
    after: tuple[AccountState, ...] = ()


def run_phases(partial: Partial, session: SessionInputs, config: SimConfig,
               through: Phase = Phase.SESSION_END) -> Partial:  # fmt: skip
    """The phases of `session` after `partial.done`, through `through`, in 5.6.3's order."""
    refuse_unapplied(config)
    state, done = partial.state, partial.done
    events, entries, after = list(partial.events), list(partial.entries), list(partial.after)
    priced, _ = _valued(session, np.zeros(len(state.qty), np.bool_))
    for phase, run in PHASES.items():
        if (done is not None and phase <= done) or phase > through:
            continue
        if phase is Phase.SESSION_START:
            state, made = _session_start(state, priced, config, entries)
            _valued(session, _needed(state, session))  # its own stops, and who left, come first
        else:
            state, made = run(state, priced, config)
        after.append(state)
        events += [(phase, event) for event in made]
        done = phase
    return Partial(state, done, tuple(events), tuple(entries), tuple(after))


def finish(partial: Partial, session: SessionInputs,
           last: Phase = Phase.SESSION_END) -> StepResult:  # fmt: skip
    """The session's result once its last phase, `last`, has run: its events settled (5.6.2,
    one reason a session), its entries with `fill` where one filled, its value at
    `close_mark`. The run's last session ends at `close_mark` (5.6.14, #918 Decisions, 9)."""
    if partial.done is not last:
        raise AssertionError(f"session {session.session} finished after {partial.done}")
    priced, status = _valued(session, np.zeros(len(partial.state.qty), np.bool_))
    entries = list(partial.entries)
    if any(event.kind == "fill" for _, event in partial.events):
        entries.append(Event("fill"))
    worth = value_minor(partial.state, priced)
    events = _listed(one_reason(list(partial.events)), partial.state, session)
    return StepResult(partial.state, partial.after, events, worth, priced.mark, status,
                      tuple(entries))  # fmt: skip


def _listed(events: tuple[tuple[Phase, OrderEvent], ...], state: AccountState,
            session: SessionInputs) -> tuple[tuple[Phase, OrderEvent], ...]:  # fmt: skip
    """Each order event with `new_listing` (5.6.5): true where the session is its name's
    listing session, false otherwise, never null; the decision's event of no order keeps none
    (#1087 Decisions, 4 and 5)."""
    first = session.new_listing
    return tuple((p, e if e.order_seq == o.NO_ORDER else dataclasses.replace(e, new_listing=bool(
        first is not None and first[state.order_instrument_idx[e.order_seq]])))
        for p, e in events)  # fmt: skip


def step_session(state: AccountState, session: SessionInputs, config: SimConfig) -> StepResult:
    """One session of one sleeve through the seven phases; the orders are the state's order
    table (5.6.1), and no other argument carries any (#918 Decisions, 1). A knob this version
    does not apply stops it before the first phase (`refuse_unapplied`)."""
    return finish(run_phases(Partial(state), session, config), session)


def _left(event: OrderEvent) -> bool:
    """Quantity left the order: an end by `CANCELLED` or `REJECTED`, or a quantity event with
    its reason; a rebase or a resize carries one only when it put quantity into
    `cancelled_qty` (#914 Decisions, 6)."""
    ended = event.kind in ("CANCELLED", "REJECTED")
    return ended or (event.kind in ("qty_cancelled", "order_rebased", "exit_resized")
                     and event.reason is not None)  # fmt: skip


def one_reason(events: list[tuple[Phase, OrderEvent]]) -> tuple[tuple[Phase, OrderEvent], ...]:
    """5.6.2, one reason a session: where quantity left the order, the `blocked` event is not
    recorded; an expiry keeps it, before `EXPIRED`. Every event that took quantity stays, and
    the last of them is the session's reason, which the reports count (#918 Decisions, 5)."""
    left = {e.order_seq for _, e in events if _left(e)}
    return tuple((p, e) for p, e in events if e.kind != "blocked" or e.order_seq not in left)
