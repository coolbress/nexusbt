"""A share event on a holding (spec 5.6.10): splits, reverse splits, stock dividends, bonus
issues and capital reductions, by the exact ratio of `_ratios`.

`due_events` reads which take effect at a session's start from the resolver (5.3.3a, 5.6.3
(1)(a)); the pending orders of the instrument are rebased beside this, by the session loop.
"""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from collections.abc import Callable, Collection
from fractions import Fraction
from typing import Any

import numpy as np

from nexusbt.accounting import _journal, _marks, _ratios, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import ActionsAt, DecimalRatioPolicy, Resolution, SessionInputs

#: The kinds whose new shares are locked until the pay date (5.6.10, 4.6).
_NEW_SHARES = frozenset({"stock_dividend", "bonus_issue"})
#: The receivables table's `kind` of a capital reduction's cash (4.6), and of each kind that
#: 4.6 sends to 5.6.11, so that the kind is kept as it is.
CAPITAL_REDUCTION_CASH = 1
CASH_KINDS = {"cash_dividend": 2, "special_dividend": 3, "return_of_capital": 4}


@dataclasses.dataclass(frozen=True, slots=True)
class Due:
    """A share event that takes effect on a holding at a session's start. `late`: its terms
    were published after it took effect (5.3.3a (6)), so the previous session's close is
    already in the new shares' terms."""

    chain_id: str
    instrument_idx: int
    ratio: Fraction
    late: bool
    ts_effective: dt.datetime
    kind: str = "split"
    cash_per_share: float | None = None
    pay_date: dt.date | None = None
    pay_status: str | None = None
    currency: str | None = None  # of `cash_per_share`; none: the instrument's (TDS 5.11)
    free: Fraction | None = None  # the ratio of the sellable shares, where others share the date
    chains: tuple[str, ...] = ()  # of events applied as one, each one's

    @property
    def first(self) -> str:
        """The chain its rows are written under: of events applied as one, the smallest of
        theirs (5.9.1's `share_change`)."""
        return min(self.chains) if self.chains else self.chain_id

    @property
    def books(self) -> bool:
        """It locks new shares or pays cash, which a pay date and the holding decide."""
        return self.kind in _NEW_SHARES or self.cash_per_share is not None


def _applies(r: Resolution | None, at: ActionsAt | None) -> bool:
    """`r`'s quantity effect has taken effect by `at`'s session start (5.3.3a (3), (4), (6))."""
    if r is None or at is None or not r.effective or r.terms_pending or r.ts_effective is None:
        return False
    return r.ts_effective <= at.ts_open


def _booked(r: Resolution) -> tuple[object, ...]:
    """What the loop books from a version: the ratio, and for new shares or cash the cash, the
    pay date and its status, which a later version may not change unseen (5.3.3a (7))."""
    e, paid = r.effects, r.kind in _NEW_SHARES or r.effects.cash_per_share is not None
    cash = (e.cash_per_share, e.currency, e.pay_date, e.pay_date_status)
    ratio = (r.kind, e.ratio_num, e.ratio_den, r.share_factor_column, e.ratio_new_per_old)
    return ratio + (cash if paid else ())


def exact_ratio(r: Resolution, policy: DecimalRatioPolicy) -> Fraction | None:
    """5.6.1 (1): a share event's exact ratio, or by `decimal_ratio` the decimal of 5.6.10's
    column; None where that excludes the instrument. Without a ratio at all it stops."""
    effects, kind = r.effects, r.kind or ""
    decimal, plus = _ratios.decimal_column(kind, r.share_factor_column, effects.ratio_new_per_old)
    if effects.ratio_num is None and decimal is None:  # no quantity to change, or none given
        raise NotImplementedError(f"a {kind} without a ratio in the loop: T3.9b, T3.11")
    return _ratios.event_ratio(r.event_id or r.chain_id, effects.ratio_num, effects.ratio_den,
                               decimal, policy, plus_one=plus).ratio  # fmt: skip


def due_events(
    now: ActionsAt,
    before: ActionsAt,
    instruments: tuple[str, ...],
    held: _state.I64,
    policy: DecimalRatioPolicy,
) -> tuple[list[Due], list[tuple[str, str]]]:
    """The share events whose quantity effect takes effect at `now`'s session: they apply at its
    start and did not at `before`'s, the previous session's (at a run's first session, the
    session before it, so that the history before the run is not applied again); a chain that
    applied at `before` and differs now stops. Also the chains of another kind
    that take effect on a holding (cash dividends are `_dividends`' to book). An event
    of 5.6.10 not built yet, two on one instrument, a version changed after it took effect and
    an event without an exact ratio stop with `NotImplementedError`."""
    found: list[Due] = []
    others: list[tuple[str, str]] = []
    for chain_id, r in now.actions.chains.items():
        was = before.actions.chains.get(chain_id)
        if was is not None and _applies(was, before):  # applied before: not again
            same = _booked(r) == _booked(was)
            # amended, cancelled or pending again; a cash distribution's that stays one is
            # `_dividends`' to read
            if not {was.kind, r.kind} <= CASH_KINDS.keys() and not (_applies(r, now) and same):
                raise NotImplementedError("a version that changes after it took effect: 5.3.3a (7)")
            continue
        if not _applies(r, now):
            continue
        if r.instrument_id not in instruments:
            raise AssertionError(f"{chain_id}: {r.instrument_id} is not in the market block")
        i = instruments.index(r.instrument_id)
        effects, kind = r.effects, r.kind or ""
        if kind not in _ratios.SPLIT_TYPE:
            others += [(chain_id, kind)] if held[i] != 0 else []
            continue
        cash = effects.cash_per_share if kind == "capital_reduction" else None
        if effects.cash_per_share is not None and cash is None:
            raise NotImplementedError(f"a {kind} with cash: 4.6 names a capital reduction's only")
        exact = exact_ratio(r, policy)
        if exact is None:  # excluded from v(e) on (5.6.1): T3.9b
            raise NotImplementedError("an event without an exact ratio in the loop: T3.9b")
        if kind in _NEW_SHARES and exact <= 1:
            raise NotImplementedError(f"a {kind} that gives no new shares: {exact}")
        at = r.ts_effective or now.ts_open  # never None here: `_applies` read it
        found.append(Due(chain_id, i, exact, at <= before.ts_open, at, kind, cash,
                         effects.pay_date, effects.pay_date_status, effects.currency))  # fmt: skip
    # an instrument's late ones first, then those on time (#969 Decisions, 6)
    groups = sorted({(d.instrument_idx, not d.late) for d in found})
    return [_one([d for d in found if (d.instrument_idx, not d.late) == g])
            for g in groups], others  # fmt: skip


def _one(group: list[Due]) -> Due:
    """The events of one instrument at one session, all late or all on time, as one, by the
    product of their ratios (#914 Decisions, 9); the sellable shares take the ratios other
    than a dividend's (17). More than one with new shares or cash, or on different dates,
    stops."""
    if len(group) == 1:
        return group[0]
    payers = [d for d in group if d.books]
    cash = any(d.cash_per_share is not None for d in group)
    if len(payers) > 1 or cash or len({d.ts_effective for d in group}) > 1:
        raise NotImplementedError("share events of one instrument at one session, with new shares"
                                  " or cash in more than one, or on different dates")  # fmt: skip
    free = math.prod((d.ratio for d in group if not d.books), start=Fraction(1))
    base = payers[0] if payers else group[0]
    ratio = math.prod((d.ratio for d in group), start=Fraction(1))
    return dataclasses.replace(base, chain_id="+".join(d.chain_id for d in group), ratio=ratio,
                               free=free, chains=tuple(d.chain_id for d in group))  # fmt: skip


@dataclasses.dataclass(frozen=True, slots=True)
class ShareChange:
    """What one share event did to one holding: the holding after, the fraction of a new share
    it left, that fraction's cash entry (`cash_in_lieu`) rounded and before rounding, both in
    minor units, and the new shares locked for sale. The events' file schema is T3.14a's."""

    instrument_idx: int
    ratio: Fraction
    qty: int
    fraction: Fraction
    cash_in_lieu_minor: int
    cash_in_lieu_unrounded: float
    locked_qty: int


def convert_holding(
    state: AccountState,
    instrument_idx: int,
    ratio: Fraction,
    prev_close: float,
    minor_unit: int,
    *,
    session: int,
    locked_until_session: int = -1,
    free_ratio: Fraction | None = None,
    new_terms: bool = False,
    chain: str = "",
) -> tuple[AccountState, ShareChange]:
    """The holding of one instrument at the start of `session`, by `ratio`: `q'` in whole
    shares, the fraction paid in cash at `prev_close`, the previous raw close, in new-share
    terms and rounded once (a short pays it), or as it is where it is a close `new_terms`
    already, one after the event (#969 Decisions, 2), and `avg_cost` and the high-water
    close divided by the ratio. The shares a long holding gains are not sellable before the start of
    `locked_until_session`, a stock dividend's or bonus issue's pay date under
    `bonus_shares_tradable = at_pay_date`; -1, or a session already here, locks none. The
    sellable shares are converted by `free_ratio` (the ratios of the date other than a
    dividend's: 1 for a dividend alone) and brought down first, and the locked shares are the
    rest, those already locked keeping their session (#914 Decisions, 13, 16 and 17). A
    holding converted is a `share_change` row of `chain`, and its fraction's cash a
    `cash_in_lieu` row (#921 Decisions, 2)."""
    i, held = instrument_idx, int(state.qty[instrument_idx])
    sellable, until = int(state.sellable_qty[i]), int(state.locked_until_session[i])
    new_lock = held > 0 and locked_until_session > session
    if new_lock and held != sellable and until != locked_until_session:
        raise NotImplementedError("new shares locked until two sessions in one holding")
    qty, fraction = _ratios.convert(held, ratio)
    unrounded = 0.0
    if fraction:
        if not (math.isfinite(prev_close) and prev_close > 0):
            raise NotImplementedError("a fraction's cash without a previous raw close")
        by = Fraction(1) if new_terms else ratio
        unrounded = _ratios.cash_in_lieu(held, fraction, by, prev_close, minor_unit)
    paid = int(_state.round_minor(np.array([unrounded]))[0])
    cash, shortfall = _state.book(state.cash_minor, paid)
    if shortfall:  # 5.6.7's list of mandatory obligations does not name it
        raise NotImplementedError("a short's fraction paid beyond the cash")
    free = (free_ratio or Fraction(1)) if new_lock else ratio  # no new lock: all are converted
    locked = qty - _ratios.convert(sellable, free)[0] if held > 0 else 0
    columns = {name: getattr(state, name).copy() for name in (
        "qty", "sellable_qty", "locked_until_session", "avg_cost", "high_water_close",
        "opened_session")}  # fmt: skip
    columns["qty"][i] = qty
    columns["sellable_qty"][i] = max(qty - locked, 0)  # a long holding's
    columns["locked_until_session"][i] = (
        (locked_until_session if new_lock else until) if locked else -1
    )
    for name in ("avg_cost", "high_water_close"):
        if math.isfinite(price := float(columns[name][i])):  # the float64 nearest `price / ratio`
            columns[name][i] = float(Fraction(price) / ratio)
    if qty == 0:  # nothing is held: the cells of an instrument that never was
        columns["avg_cost"][i] = columns["high_water_close"][i] = np.nan
        columns["opened_session"][i] = -1
    state = dataclasses.replace(state, cash_minor=cash, **columns)
    at = {"session": session, "instrument_idx": i}
    if qty != held:
        state, _ = _journal.note(state, "share_change", chain, qty_delta=qty - held, **at)
    if paid:
        state, _ = _journal.note(state, "cash_in_lieu", chain, amount_minor=paid,
                                 unrounded=unrounded, **at)  # fmt: skip
    return state, ShareChange(i, ratio, qty, fraction, paid, unrounded, locked)


def convert_since(state: AccountState, i: int, ratio: Fraction, prev_close: float,
                  minor_unit: int, *, session: int, then: int,
                  low: int = 0, new_terms: bool = False,
                  chain: str = "") -> AccountState:  # fmt: skip
    """An event applied late (#914 Decisions, 19): `then`, held at the effective session's
    start, is converted, its fraction paid by `prev_close` and `new_terms` as
    `convert_holding` reads them; what was traded since stays. A short, a cost to split, or
    more sold since, now or by `low` at a start between, than the conversion leaves to sell
    (#969 Decisions, 10) stops."""
    traded = NotImplementedError("a late share event on a holding traded since: T3.5c")
    since = int(state.qty[i]) - then
    if since and (then < 0 or then + since < 0 or np.isfinite(state.avg_cost[i])
                  or np.isfinite(state.high_water_close[i])):  # fmt: skip
        raise traded
    if then == 0:  # nothing was held at the effective session: nothing to convert
        return state
    opened = int(state.opened_session[i])
    qty, sellable = state.qty.copy(), state.sellable_qty.copy()
    qty[i], sellable[i] = qty[i] - since, sellable[i] - since
    state, _ = convert_holding(dataclasses.replace(state, qty=qty, sellable_qty=sellable), i,
                               ratio, prev_close, minor_unit, session=session,
                               new_terms=new_terms, chain=chain)  # fmt: skip
    sold = min(since, low)  # a holding in the market could not have sold more
    if sold < 0 < then and min(int(state.qty[i]), int(state.sellable_qty[i])) + sold < 0:
        raise traded
    qty, sellable, first = state.qty.copy(), state.sellable_qty.copy(), state.opened_session.copy()
    qty[i], sellable[i] = qty[i] + since, sellable[i] + since
    first[i] = opened if qty[i] else first[i]
    return dataclasses.replace(state, qty=qty, sellable_qty=sellable, opened_session=first)


def convert_composed(state: AccountState, i: int, ratio: Fraction, prev_close: float,
                     minor_unit: int, *, session: int, then: int, ends: int,
                     new_terms: bool = False, chain: str = "") -> AccountState:  # fmt: skip
    """A late consolidation that alone leaves a fraction, with later share events applied
    (#969 Decisions, 9): `then` is converted and its fraction paid, and the holding is
    `ends`, which those events make of the result; its `share_change` row is that change of
    the holding. Locked shares stop."""
    if state.locked_until_session[i] >= 0 or state.sellable_qty[i] != state.qty[i]:
        raise NotImplementedError("a late share event and another share event since, with a"
                                  " fraction or cash: what was booked would change")  # fmt: skip
    qty, sellable = state.qty.copy(), state.sellable_qty.copy()
    was, row = int(qty[i]), len(state.journal_kind)
    qty[i] = sellable[i] = then
    state, _ = convert_holding(dataclasses.replace(state, qty=qty, sellable_qty=sellable), i,
                               ratio, prev_close, minor_unit, session=session,
                               new_terms=new_terms, chain=chain)  # fmt: skip
    qty, sellable = state.qty.copy(), state.sellable_qty.copy()
    qty[i] = sellable[i] = ends
    delta = state.journal_qty_delta.copy()
    delta[row] = ends - was  # `then` is not 0: the row is the holding's
    return dataclasses.replace(state, qty=qty, sellable_qty=sellable, journal_qty_delta=delta)


def _split_took_effect(inputs: SessionInputs, i: int,
                       within: Callable[[Resolution, dt.datetime], bool]) -> bool:  # fmt: skip
    """A share event of instrument `i` that has effect, applied or not, is `within`."""
    chains = () if inputs.actions is None else inputs.actions.actions.chains.values()
    return any(r.kind in _ratios.SPLIT_TYPE and r.instrument_id == inputs.instruments[i]
               and r.effective and r.ts_effective is not None and within(r, r.ts_effective)
               for r in chains)  # fmt: skip


def late_price(inputs: SessionInputs, i: int, first: int, due: Due) -> tuple[float, bool]:
    """What a late event's fraction is paid by (#969 Decisions, 2), and whether that is in
    the new shares' terms already: the valuation price of the session before the effective
    one, `first`, which is its raw close or the last one with the factors since (5.6.3 (6));
    where the data holds no close before, the first valid one from `first` on. NaN, which
    stops a fraction: a session not given up to the one read, no valid close yet, a halt
    before `first` with an earlier split not published by then, whose factor the valuation
    price cannot hold, or a first close after another share event took effect from the late
    one's time on, which is in that one's terms too.
    With `last_close`, the loop's own prices, a halt's price is `_factored`'s, from the last
    valid raw close in `past_prices` before `first`, a `no_trade` bar's reference close
    included as the valuation reads it (#918 Decisions, 6), or before the run where the run
    has none (`_before_run`); NaN where that or its start is not given."""
    effective, own = due.ts_effective, set(due.chain_id.split("+"))
    starts = {n: ts for n, ts, _ in inputs.held_at_starts}
    past = {n: (float(mark[i]), float(close[i])) for n, mark, close in inputs.past_prices}
    mark, close = past.get(first - 1, (math.nan, math.nan))
    if first - 1 not in past:
        return math.nan, False
    if mark > 0:
        since = starts.get(first - 1)
        unheld = not close > 0 and _split_took_effect(inputs, i, lambda r, at: at < effective
            and (since is None or r.terms_pending or (r.ts_terms or since) > since))  # fmt: skip
        if unheld or close > 0 or inputs.last_close is None:
            return (math.nan if unheld else mark), False
        last = max((n for n, found in past.items() if n < first and found[1] > 0), default=-1)
        if last < 0:  # none in the run before `first`: the last one before the run, if any
            return _before_run(inputs, i, first, past.keys(), since), False
        if since is None or not set(range(last, first)) <= past.keys() or last not in starts:
            return math.nan, False
        return _factored(inputs, i, past[last][1], _marks.micros(starts[last]), since), False
    later = range(first, inputs.session)  # a session not given ends the search
    n = next((n for n in later if n not in past or past[n][1] > 0), -1)
    until = starts.get(n)
    if n not in past or until is None:
        return math.nan, False
    other = _split_took_effect(
        inputs, i, lambda r, at: r.chain_id not in own and effective <= at <= until
    )
    return (math.nan if other else past[n][1]), True


def _before_run(inputs: SessionInputs, i: int, first: int, given: Collection[int],
                since: dt.datetime | None) -> float:  # fmt: skip
    """`late_price`'s halt before `first` where no session of the run before it has a valid
    close: the last one before the run, `last_close` with its session's start, as
    `previous_close` reads it (#984's note). It is that only where it started before the
    session before `first`, `since`, and the run's sessions up to `first` are all given;
    NaN, which stops the fraction, otherwise."""
    last, opened = inputs.last_close, inputs.last_close_open_us
    if last is None or opened is None or since is None or not last[i] > 0 or not given:
        return math.nan
    if not set(range(min(given), first)) <= set(given) or not opened[i] < _marks.micros(since):
        return math.nan
    return _factored(inputs, i, float(last[i]), int(opened[i]), since)


def _factored(inputs: SessionInputs, i: int, close: float, since_us: int,
              until: dt.datetime) -> float:  # fmt: skip
    """5.6.10's `prev_close_raw` after a halt (#917 Decisions, 7): `close`, instrument `i`'s
    last valid one (#918 Decisions, 6), of the session that started at `since_us`, times the
    price factors of the events that took effect after it by `until`, as the resolver knows
    them at this session's start. NaN, which stops a fraction, where one with its terms out
    has no usable factor, or where a cash distribution still waits for its amount (8).
    Another event waiting for its terms is in no price yet (5.3.4), as a waiting split is in
    no holding."""
    if inputs.actions is None:
        return close
    for r in inputs.actions.actions.chains.values():
        mine = r.kind in CASH_KINDS and r.instrument_id == inputs.instruments[i]
        waits = mine and r.effective and r.terms_pending and r.affects != "none" and r.ts_effective
        if waits and since_us < _marks.micros(waits) <= _marks.micros(until):
            return math.nan
    n = len(inputs.instruments)
    last = np.full(n, np.nan)
    last[i] = close
    prices, _ = _marks.valuation_prices(
        np.full(n, np.nan), last, np.full(n, since_us), ActionsAt(until, inputs.actions.actions),
        inputs.instruments, np.zeros(n, np.bool_))  # fmt: skip
    return float(prices[i])


def previous_close(inputs: SessionInputs, i: int) -> float:
    """5.6.10's `prev_close_raw` of an event on time: `prev_mark`, the previous session's
    price, but where the loop has the last closes and that session had none, `_factored`."""
    last, opened = inputs.last_close, inputs.last_close_open_us
    if last is not None and opened is not None and inputs.before is not None and last[i] > 0:
        until = inputs.before.ts_open
        if opened[i] < _marks.micros(until):
            return _factored(inputs, i, float(last[i]), int(opened[i]), until)
    return math.nan if inputs.prev_mark is None else float(inputs.prev_mark[i])


def close_before(inputs: SessionInputs, i: int) -> float:
    """The previous session's valid raw close (#918 Decisions, 6), NaN without one: what the
    fraction of an event on time is paid by where a late one is applied at the same start
    (#969 Decisions, 12), as the valuation price may be in the terms from before the late
    one."""
    last = inputs.session - 1
    return next((float(c[i]) for n, _, c in inputs.past_prices if n == last), math.nan)


def _applied_shares(inputs: SessionInputs, i: int,
                    today: bool = False) -> list[tuple[dt.datetime, Resolution]]:  # fmt: skip
    """The share events of instrument `i` that applied at the previous session's start or
    before, each with the time from which it could be applied: effective, its terms out.
    With `today`, those applied late at this session's start too."""
    now, before = inputs.actions, inputs.before
    if now is None or before is None:
        return []
    read = [r for r in before.actions.chains.values() if _applies(r, before)]
    for chain_id, r in now.actions.chains.items() if today else ():
        was = before.actions.chains.get(chain_id)
        late = r.ts_effective is not None and r.ts_effective <= before.ts_open
        if late and _applies(r, now) and not _applies(was, before):
            read.append(r)
    return [(max(r.ts_effective, r.ts_terms or r.ts_effective), r) for r in read
            if r.kind in _ratios.SPLIT_TYPE and r.instrument_id == inputs.instruments[i]
            and r.ts_effective]  # fmt: skip


def counted_between(inputs: SessionInputs, i: int, first: int, ex: int) -> set[str]:
    """The share events of instrument `i`, by chain id, whose shares a dividend ex at
    session `ex` counts and the holding at `first`'s start does not: applied from that start
    to the one before `ex`'s, or late at `ex`'s own (#969 Decisions, 3). `ex` may be this
    session. None where `held_at_starts` has not the sessions read: a late event with
    another one since has already stopped there."""
    if inputs.actions is None:
        return set()
    starts = {n: ts for n, ts, _ in inputs.held_at_starts}
    starts[inputs.session] = inputs.actions.ts_open
    since, until, at_ex = (starts.get(n) for n in (first - 1, ex - 1, ex))
    if since is None or until is None or at_ex is None:
        return set()
    return {r.chain_id for ready, r in _applied_shares(inputs, i, today=True)
            if since < ready <= at_ex and r.ts_effective and (
                ready <= until or r.ts_effective <= until)}  # fmt: skip


def lowest_trade(inputs: SessionInputs, i: int, first: int, then: int) -> int:
    """The lowest net trade of instrument `i` since the effective session `first`, as a later
    start shows it against `then`, 0 or below. 0 where another share event was applied
    since: the starts are then not in `then`'s shares, and any trade stops (`kept_since`)."""
    since = next(ts for n, ts, _ in inputs.held_at_starts if n == first - 1)
    if any(ready > since for ready, _ in _applied_shares(inputs, i)):
        return 0
    return min([0] + [int(qty[i]) - then for n, _, qty in inputs.held_at_starts if n >= first])


#: Share events as (when each took effect, its ratio).
Dated = list[tuple[dt.datetime, Fraction]]


def in_effective_order(qty: int, events: Dated) -> tuple[int, bool]:
    """`qty` converted by `events`, (when it took effect, ratio), as they took effect, in
    whole shares after each date, those of one date by their product (5.6.10, #969
    Decisions, 8), and whether any date left a fraction."""
    fraction = False
    for date in sorted({at for at, _ in events}):
        ratio = math.prod((q for at, q in events if at == date), start=Fraction(1))
        qty, left = _ratios.convert(qty, ratio)
        fraction = fraction or bool(left)
    return qty, fraction


def _dated(events: list[Resolution], policy: DecimalRatioPolicy) -> Dated:
    """`in_effective_order`'s events of applied share events."""
    read = ((r.ts_effective, exact_ratio(r, policy)) for r in events)
    return [(at, ratio) for at, ratio in read if at is not None and ratio is not None]


def kept_since(inputs: SessionInputs, i: int, qty: int, first: int, then: int,
               late: tuple[dt.datetime, Fraction] | None,
               policy: DecimalRatioPolicy) -> tuple[int, int | None]:  # fmt: skip
    """The `then` that `convert_since` takes for a late event of instrument `i`, `late` its
    effective time and ratio, `qty` held now. `then`, held at the start of the effective
    session `first`, unless another share event of the name was applied from that start on.
    The shares that one made are no trade, and the event composes with it (#969 Decisions,
    1): `qty`, the whole holding, is converted. That needs every start from the earliest
    effective session among them, no change of the holding since but by share events (no
    fill's session is recorded), no cash from `first` on, and no fraction on any effective
    date, read one date at a time: on the account, with the late event first, nor as they
    all took effect; else it stops. With no `late`, its ratio not out yet, no fraction
    stops it: only a trade, cash or a missing start. The second value is None, but for one
    case (Decisions, 9): the only fraction is the one a late consolidation leaves of `then`,
    every other event having taken effect after it; it is then the holding they make of
    that, which `convert_composed` takes."""
    if inputs.actions is None:
        raise AssertionError("a late share event without the resolver")
    starts = {n: (ts, int(held[i])) for n, ts, held in inputs.held_at_starts}
    starts[inputs.session] = (inputs.actions.ts_open, qty)
    # with no `late`, `qty` is before (a), and what is applied late today is another one
    booked = _applied_shares(inputs, i, today=late is None)
    since = starts[first - 1][0]  # what was applied at `first` or later came after this
    others = [r for ready, r in booked if ready > since]
    if not others:
        return then, None
    what = "a late share event and another share event since"
    # One of them that took effect before `first`: a trade from its session on is in its shares.
    lo = min([first] + [min(n for n, (ts, _) in starts.items() if ts >= r.ts_effective)
                        for r in others if r.ts_effective])  # fmt: skip
    if not set(range(lo - 1, inputs.session)) <= starts.keys():
        raise NotImplementedError(f"{what}, without every session's holding since")
    # the holding with the late event first
    shares, left = _ratios.convert(then, Fraction(1) if late is None else late[1])
    paid, fraction = False, False  # `fraction`: one that is not the late event's of `then`
    for n in range(lo, inputs.session):
        previous, ts = starts[n - 1][0], starts[n][0]
        applied = [r for ready, r in booked if previous < ready <= ts]
        dated = _dated(applied, policy)
        after, on_account = in_effective_order(starts[n][1], dated)
        if after != starts[n + 1][1]:
            raise NotImplementedError(f"{what}, and a trade since: no fill's session is recorded")
        if n >= first:
            cash = any(r.effects.cash_per_share is not None for r in applied)
            paid = paid or (cash and starts[n][1] != 0)
            shares, with_late = in_effective_order(shares, dated)
            fraction = fraction or on_account or with_late
    alone = late is not None and left and late[1] < 1 and not (paid or fraction)
    if alone and late and all(r.ts_effective and r.ts_effective > late[0] for r in others):
        # as they took effect, which may not be the order the others were applied in
        ends, more = in_effective_order(_ratios.convert(then, late[1])[0], _dated(others, policy))
        if not more:
            return qty, ends
    if late is not None:  # and as the events took effect, the late one at its own date
        fraction = fraction or bool(left)
        fraction = fraction or in_effective_order(then, [late, *_dated(others, policy)])[1]
    if paid or (late is not None and fraction):
        raise NotImplementedError(f"{what}, with a fraction or cash: what was booked would change")
    return qty, None


def pay_session(calendar: tuple[dt.date, ...], pay_date: dt.date | None, session: int) -> int:
    """The session of a pay date. None, a date before `session`, past the calendar or on no
    session stops: 5.6.11 rules those for cash dividends, and 5.6.10 not for these events."""
    at = -1 if pay_date is None else bisect.bisect_left(calendar, pay_date)
    if not session <= at < len(calendar) or calendar[at] != pay_date:
        raise NotImplementedError(f"a pay date {pay_date} that is no session from {session} on")
    return at


def book_due(state: AccountState, due: Due, prev_close: float, minor_unit: int, *,
             session: int, ts_open_us: int, calendar: tuple[dt.date, ...],
             lock_new: bool, currency: str | None = None) -> AccountState:  # fmt: skip
    """A due event on time on the holding (5.6.10): a stock dividend's or bonus issue's new
    shares locked until the pay date's session when `lock_new` (none without a pay date), and
    a capital reduction's cash, `q x cash_per_share` on the holding before it, a receivable
    paid at the pay date's session (4.6, G-34)."""
    i, held = due.instrument_idx, int(state.qty[due.instrument_idx])
    lock = due.kind in _NEW_SHARES and lock_new and due.pay_date is not None and held > 0
    reads = lock or (due.cash_per_share is not None and held != 0)  # the pay date is read
    if reads and due.pay_status not in (None, "observed"):
        raise NotImplementedError(f"a {due.kind}'s pay date {due.pay_status}: 5.6.11's")
    until = pay_session(calendar, due.pay_date, session) if lock else -1
    free = due.free if lock else None  # where a split shares the date (#914 Decisions, 17)
    state, _ = convert_holding(state, i, due.ratio, prev_close, minor_unit, session=session,
                               locked_until_session=until, free_ratio=free,
                               chain=due.first)  # fmt: skip
    if due.cash_per_share is None or held == 0:
        return state
    if due.currency is not None and due.currency != currency:  # #914 Decisions, 20
        raise NotImplementedError(f"a {due.kind}'s cash in {due.currency}, not {currency}")
    if held < 0:
        raise NotImplementedError("a capital reduction's cash on a short: 5.6.7")
    paid = pay_session(calendar, due.pay_date, session)
    unrounded = held * due.cash_per_share * 10.0**minor_unit
    amount = int(_state.round_minor(np.array([unrounded]))[0])
    return receivable(state, due.first, i, amount, unrounded, session=session,
                      kind=CAPITAL_REDUCTION_CASH, pay_session=paid, estimated=False,
                      ts_known=ts_open_us)  # fmt: skip


def receivable(state: AccountState, chain: str, i: int, amount: int, unrounded: float, *,
               session: int, ts_known: int, entitled: bool = True, tax: int = 0,
               **row: object) -> AccountState:  # fmt: skip
    """`state` with a receivable of `amount` less `tax` on instrument `i`, `row` its other
    columns: a `receivable_booked` row of `chain`, after the `dividend_entitlement` row that
    puts `amount` in `distributions` where `entitled` (#921 Decisions, 10: a capital
    reduction's cash is one too), and a `dividend_tax` row of `-tax` where it is not 0, in
    `taxes` (5.6.11)."""
    at = {"session": session, "instrument_idx": i, "ts_known": ts_known}
    if entitled:
        state, _ = _journal.note(state, "dividend_entitlement", chain, amount_minor=amount,
                                 unrounded=unrounded, **at)  # fmt: skip
    if tax:
        state, _ = _journal.note(state, "dividend_tax", chain, amount_minor=-tax,
                                 unrounded=float(-tax), **at)  # fmt: skip
        amount, unrounded = amount - tax, unrounded - tax
    state, booked = _journal.note(state, "receivable_booked", chain, amount_minor=amount,
                                  unrounded=unrounded, **at)  # fmt: skip
    return add_row(state, "receivable", instrument_idx=i, amount_minor=amount,
                   ts_known=ts_known, journal_row=booked, **row)  # fmt: skip


def add_row(state: AccountState, table: str, **row: object) -> AccountState:
    """`state` with one more row of `table`, `row` naming its columns without the prefix. A
    receivable given without the row that booked it has none (-1)."""
    if table == "receivable":
        row = {"journal_row": -1, **row}
    grown: dict[str, Any] = {}
    for k, v in row.items():
        column = getattr(state, f"{table}_{k}")
        grown[f"{table}_{k}"] = np.append(column, np.asarray(v, column.dtype))
    return dataclasses.replace(state, **grown)


def pay(state: AccountState, session: int) -> AccountState:
    """5.6.3 (1)(c): the receivables whose pay session has come, to cash, each a
    `receivable_paid` row of the chain that booked it, a cash distribution's chain then
    marked paid in the `booked_` cells, and paid on an estimated date where it was (6.6 E28)."""
    due = state.receivable_pay_session <= session
    if not due.any():
        return state
    ids = [*state.journal_event_chain_id.to_pylist(), ""]  # row -1: no chain
    rows = np.flatnonzero(due).tolist()
    chains = [ids[state.receivable_journal_row[k]] for k in rows]
    guessed = [ids[state.receivable_journal_row[k]] for k in rows if state.receivable_estimated[k]]
    cells = state.booked_event_chain_id.to_numpy(zero_copy_only=False)
    booked, estimated = np.isin(cells, chains), np.isin(cells, guessed)
    state = dataclasses.replace(
        state, booked_paid=np.where(booked, 1, state.booked_paid).astype(np.int8),
        booked_paid_estimated=np.where(estimated, 1, state.booked_paid_estimated)
        .astype(np.int8))  # fmt: skip
    for k in np.flatnonzero(due).tolist():
        state, _ = _journal.note(
            state, "receivable_paid", ids[state.receivable_journal_row[k]], session=session,
            instrument_idx=int(state.receivable_instrument_idx[k]),
            amount_minor=int(state.receivable_amount_minor[k]),
            unrounded=float(state.receivable_amount_minor[k]),
            ts_known=int(state.receivable_ts_known[k]))  # fmt: skip
    cash = state.cash_minor + int(state.receivable_amount_minor[due].sum())
    kept = {f.name: getattr(state, f.name)[~due] for f in dataclasses.fields(state)
            if f.name.startswith("receivable_")}  # fmt: skip
    return dataclasses.replace(state, cash_minor=cash, **kept)


def unlock(state: AccountState, session: int) -> AccountState:
    """At `session_start` of `session`: the new shares whose `locked_until_session` has come
    enter `sellable_qty` (5.6.10, 5.6.3 (1)), so an order of that session's open can sell
    them."""
    due = (state.locked_until_session >= 0) & (state.locked_until_session <= session)
    if not due.any():
        return state
    sellable = np.where(due, np.maximum(state.qty, 0), state.sellable_qty)
    until = np.where(due, -1, state.locked_until_session).astype(np.int32)
    return dataclasses.replace(state, sellable_qty=sellable, locked_until_session=until)
