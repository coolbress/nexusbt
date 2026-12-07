"""A cash dividend at a session's start (spec 5.6.11) for the holding at the previous close:
where its amount is known, a receivable, which `_actions.pay` pays; else an entitlement of
unknown amount, a receivable from the session whose start has the amount."""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from collections.abc import Callable, Container, Mapping
from fractions import Fraction
from typing import Any

import numpy as np
import pyarrow as pa

from nexusbt.accounting import _actions, _journal, _ratios, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import ActionsAt, CapabilityError, Resolution, SessionInputs

CASH_KINDS = _actions.CASH_KINDS
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _in_effect(r: Resolution | None, at: ActionsAt) -> bool:
    """`r` has effect at `at`'s session start, its terms published or not (5.3.3a (3), (4))."""
    if r is None or not r.effective or r.ts_effective is None:
        return False
    return r.ts_effective <= at.ts_open


def taking_effect(now: ActionsAt, before: ActionsAt,
                  kinds: Container[str] = CASH_KINDS) -> list[tuple[str, Resolution]]:  # fmt: skip
    """The chains of `kinds`, the cash distributions unless given, by chain id, that have
    effect at `now`'s session start and had none at `before`'s: once each, whenever their
    amount is published."""
    return [(chain_id, r) for chain_id, r in now.actions.chains.items()
            if r.kind in kinds and _in_effect(r, now)
            and not _in_effect(before.actions.chains.get(chain_id), before)]  # fmt: skip


def _taxed(r: Resolution, withholding: object) -> bool:
    """5.6.11: a withholding other than 0 is taken from `r`: not from a return of capital,
    nor where the amount is already `net`."""
    rates = withholding.values() if isinstance(withholding, Mapping) else (withholding,)
    taxable = r.kind != "return_of_capital" and r.effects.gross_or_net != "net"
    return taxable and any(rate not in (None, 0) for rate in rates)


def changed(now: ActionsAt, before: ActionsAt,
            withholding: object = None) -> list[tuple[Resolution, Resolution, bool]]:  # fmt: skip
    """The cash distribution chains whose amount had effect at `before`'s session start and
    that differ now in what was read from them: (as it was, as it is, whether it is 5.3.3a
    (7)'s other amount or cancellation, with the name, kind and ex-date as they were)."""
    out = []
    for chain_id, was in before.actions.chains.items():
        if was.kind not in CASH_KINDS or not _actions._applies(was, before):
            continue
        r = now.actions.chains[chain_id]
        same = (r.kind, r.instrument_id, r.ts_effective) == (
            was.kind, was.instrument_id, was.ts_effective)  # fmt: skip
        applies = _actions._applies(r, now)
        retaxed = applies and _taxed(r, withholding) != _taxed(was, withholding)
        if same and applies and not retaxed and _actions._booked(r) == _actions._booked(was):
            continue
        other = applies and (retaxed or r.effects.cash_per_share != was.effects.cash_per_share)
        out.append((was, r, r.status == "cancelled" or (same and other)))
    return out


_REVIVED = "a cash dividend cancelled before its amount is published, and paid in a later version"
_REVIVED_WHY = ("5.3.3a (3) and (7) do not say whether a later version gives the entitlement"
                " back, and dropping it would leave out what the data pays")  # fmt: skip
_REVIVED_GAP = ("the spec does not say whether a later version gives back an entitlement that a"
                " cancellation took away")  # fmt: skip


def ex_date_moved(r: Resolution, inputs: SessionInputs) -> CapabilityError:
    """E18 of #1083 Decision 1 (f) and 6: a later version moves the ex-date of a dividend
    held at its ex-date, booked or its amount to come, and the spec gives the holding of
    neither date."""
    return no_rule(r, inputs, "a later version moves the ex-date of a cash dividend already"
                   " entitled", "5.3.3a (7) and (10) give no holding for an entitlement whose"
                   " date moves, and booking either date's holding would be a number the spec"
                   " does not have", "5.3.3a (7) and (10)", "the spec gives no holding for an"
                   " entitled dividend whose ex-date moves")  # fmt: skip


def no_rule(r: Resolution, inputs: SessionInputs, what: str, why: str, clause: str,
            gap: str) -> CapabilityError:  # fmt: skip
    """An E18 on a held cash dividend where the spec has no rule (#1083 Decisions 1 (f),
    6, 8): no ticket named, the gap said in `more`."""
    day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
    return CapabilityError(
        what=what,
        where=f"corporate_actions, on dividend {r.chain_id} of {r.instrument_id},"
        f" read at the session of {day}",
        why=why,
        fix=f"end the run before {day}, or leave {r.instrument_id} out of the strategy's universe",
        more=f"spec {clause}, 5.6.11 and 6.6 E18; {gap}",
        layer=f"config — corporate_actions dividend {r.chain_id}",
    )


def _rate(withholding: object) -> Fraction:
    """The run's market's withholding, as the decimal it is written as: a table by market
    reaches the loop as that market's cell (`api._knobs.loop_knobs`), and one whose cells
    differ stops."""
    cells = withholding.values() if isinstance(withholding, Mapping) else (withholding,)
    rates = sorted({float(rate or 0) for rate in cells if isinstance(rate, int | float | None)})
    if len(rates) != 1:
        raise AssertionError(f"a withholding by market in the loop: {rates}")
    return Fraction(str(rates[0]))


def tax(r: Resolution, held: int, cash: float, withholding: object, minor_unit: int) -> Fraction:
    """5.6.11's withholding on `held x cash`, exactly, in minor units: 0 where none is taken
    from `r`. The decimals are those written, so 100 x 500 x 0.154 is 7,700, not a float near
    it (#1083 Decision 2)."""
    if not _taxed(r, withholding):
        return Fraction(0)
    return held * Fraction(str(cash)) * Fraction(10) ** minor_unit * _rate(withholding)


def _refused(r: Resolution, held: int, withholding: object,
             withheld: Fraction | None = None) -> None:  # fmt: skip
    """What stops a dividend on `held` shares: a short, and a withholding whose tax, `withheld`,
    is not a whole number of minor units, or not known yet (#1083 Decision 2: rounding it is
    the pack's `[rounding]`, T3.23)."""
    if held < 0:
        raise NotImplementedError("a cash dividend on a short holding: 5.6.11's obligation")
    if _taxed(r, withholding) and (withheld is None or withheld.denominator != 1):
        raise CapabilityError(
            what="a cash dividend with a withholding other than 0 is not built yet",
            where=f"[dividends] withholding, on dividend {r.chain_id} of {r.instrument_id}",
            why="5.6.11 books q x D x (1 - withholding); the amount before tax is too much",
            fix="leave [dividends] withholding out of the config: it is 0 in every market",
            more="spec 5.6.11 and 6.6 E18; tickets T3.10 and T3.23",
            layer="config — [dividends] withholding")  # fmt: skip


def _amount(held: int, cash: float, minor_unit: int) -> int:
    """`held x D` in minor units, rounded once."""
    return int(_state.round_minor(np.array([held * cash * 10.0**minor_unit]))[0])


def shares_after(qty: int, then: int, ratio: Fraction) -> int:
    """`qty` held at an ex-date, in the shares after a split that took effect before it and
    was not yet in the account: `then`, held at the split's effective session's start, is
    converted to whole shares, and what was traded since stays (5.3.3a (6), 5.6.11)."""
    shares = _ratios.convert(then, ratio)[0] + qty - then
    if min(qty, then, shares) < 0:
        raise NotImplementedError("a cash dividend on a short holding: 5.6.11's obligation")
    return shares


def book(state: AccountState, r: Resolution, i: int, held: int, inputs: SessionInputs,
         withholding: object = None, known: dt.datetime | None = None, entitled: bool = False,
) -> AccountState:  # fmt: skip
    """The dividend `r`, its amount published, on `held` shares of instrument `i`: a
    receivable of `held x D`, 0 included, less its withholding, a `dividend_tax` row, to be
    paid at the first session on or after the pay date. A pay date that has passed is paid in
    this session (5.6.11); the `pay_before_ex` count and E30 are not written yet. `known`:
    when the amount became public, if not at the version's terms time. `entitled`: its
    `dividend_entitlement` row was written at the ex-date, before its amount was known. The
    chain is kept in the `booked_` cells, which a later version is corrected against."""
    gross, unrounded, withheld = money(r, held, inputs, withholding)
    if r.ts_terms is None:
        raise AssertionError(  # pragma: no cover - a version past terms_pending has ts_terms
            "a cash dividend without its terms time"
        )
    micros = ((known or r.ts_terms) - _EPOCH) // dt.timedelta(microseconds=1)
    state = _actions.receivable(
        state, r.chain_id, i, gross, unrounded, session=inputs.session, ts_known=micros,
        entitled=not entitled, tax=withheld, kind=CASH_KINDS[r.kind or ""],
        pay_session=pay_session(r, inputs),
        estimated=r.effects.pay_date_status == "estimated")  # fmt: skip
    return register(state, r, i, held, gross - withheld, ex_session(r, inputs))


def ex_session(r: Resolution, inputs: SessionInputs) -> int:
    """The calendar position of the session `r` took effect in: this one where it took effect
    since the session before, else the first start kept at or after it; -1 where neither
    says."""
    before, ex = inputs.before, r.ts_effective
    if ex is None:  # pragma: no cover - booked at its ex-date, so ts_effective is set
        return -1
    if before is not None and before.ts_open < ex:
        return inputs.session
    return min((s for s, ts, _ in inputs.held_at_starts if ts >= ex), default=-1)


def estimated_used(state: AccountState) -> int:
    """6.6 E28: the cash dividends booked on a holding whose pay date in use was `estimated`:
    paid on such a date, or still owed on one."""
    owed = (state.booked_paid == 0) & (state.booked_pay_status == STATUSES.index("estimated"))
    return int(state.booked_paid_estimated.astype(bool).sum() + owed.sum())


def paid_before_ex(state: AccountState, calendar: tuple[dt.date, ...]) -> int:
    """5.6.11 `pay_before_ex`: the cash dividends booked on a holding whose pay date is before
    the date of their ex-date's session, paid at that session's start instead."""
    count = 0
    for day, ex in zip(state.booked_pay_date.tolist(), state.booked_ex_session.tolist(),
                       strict=True):  # fmt: skip
        if day >= 0 and 0 <= ex < len(calendar):
            count += (calendar[ex] - _EPOCH.date()).days > day
    return count


def money(r: Resolution, held: int, inputs: SessionInputs,
          withholding: object) -> tuple[int, float, int]:  # fmt: skip
    """What `r`, its amount published, gives on `held` shares: `held x D` in minor units,
    rounded once, before rounding, and its withholding; what stops a dividend stops here."""
    effects = r.effects
    cash = effects.cash_per_share
    if cash is None or not (math.isfinite(cash) and cash >= 0):
        raise NotImplementedError(f"a cash dividend whose cash_per_share is {cash}")
    withheld = tax(r, held, cash, withholding, inputs.minor_unit)
    _refused(r, held, withholding, withheld)
    if effects.pay_date is None or effects.pay_date_status not in STATUSES:
        raise NotImplementedError(f"a cash dividend's pay date {effects.pay_date}"
                                  f" ({effects.pay_date_status})")  # fmt: skip
    if effects.currency is not None and effects.currency != inputs.currency:  # #914, 20
        raise NotImplementedError(f"a cash dividend's cash in {effects.currency},"
                                  f" not {inputs.currency}")  # fmt: skip
    return (
        _amount(held, cash, inputs.minor_unit),
        held * cash * 10.0**inputs.minor_unit,
        int(withheld),
    )


def pay_session(r: Resolution, inputs: SessionInputs) -> int:
    """The session `r`'s cash is paid at: the first on or after its pay date, and not before
    this one (5.6.11); with no session on or after it, the position after the last one,
    never reached."""
    if inputs.session >= len(inputs.calendar) or r.effects.pay_date is None:
        raise AssertionError(  # pragma: no cover - money() stops no pay date; a loop session
            "a cash dividend without the calendar or its pay date"
        )
    return max(bisect.bisect_left(inputs.calendar, r.effects.pay_date), inputs.session)


#: The codes of `booked_pay_status`: TDS 5.11's `pay_date_status` values that are read,
#: `missing` aside (a declared date is `declared`, 5.6.11).
STATUSES = (None, "observed", "estimated", "declared")


def settlement(r: Resolution) -> tuple[int, int]:
    """`r`'s pay date as days since 1970 (-1 none) and its status's code, as `booked_` keeps
    them."""
    paid = r.effects.pay_date
    return (-1 if paid is None else (paid - _EPOCH.date()).days,
            STATUSES.index(r.effects.pay_date_status))  # fmt: skip


def register(state: AccountState, r: Resolution, i: int, held: int, amount: int,
             ex_at: int = -1) -> AccountState:  # fmt: skip
    """`state` with `r` booked on `held` shares of instrument `i`, `amount` the money its
    receivable holds, `ex_at` its ex-date's session, in the `booked_` cells."""
    if r.ts_effective is None:
        raise AssertionError(  # pragma: no cover - booked at its ex-date: ts_effective is set
            "a cash dividend booked without its ex-date"
        )
    day, status = settlement(r)
    ex = (r.ts_effective - _EPOCH) // dt.timedelta(microseconds=1)
    state = _actions.add_row(state, "booked", instrument_idx=i, qty=held, amount_minor=amount,
                             paid=0, ts_effective=ex, pay_date=day,
                             pay_status=status, paid_moved=0, ex_session=ex_at,
                             paid_estimated=0)  # fmt: skip
    ids = state.booked_event_chain_id
    return dataclasses.replace(
        state, booked_event_chain_id=pa.concat_arrays([ids, pa.array([r.chain_id], ids.type)])
    )


def _after_the_fact(inputs: SessionInputs, chain_id: str, shares: int) -> int:
    """The amount that turned out on `shares`, for `nav_economic` alone (5.6.9): by the whole
    package's version, 0 where that gives none."""
    if inputs.after_the_fact is None:
        raise AssertionError("an entitlement of unknown amount without the resolver after the fact")
    last = inputs.after_the_fact.chains.get(chain_id)
    cash = last.effects.cash_per_share if last is not None and last.effective else None
    if cash is None or not (math.isfinite(cash) and cash >= 0):
        return 0
    return _amount(shares, cash, inputs.minor_unit)


def entitle(state: AccountState, r: Resolution, i: int, held: int, inputs: SessionInputs,
            withholding: object = None, turns_out: int | None = None,
) -> AccountState:  # fmt: skip
    """An entitlement of unknown amount for `held` shares, that quantity fixed (5.3.3a (4));
    `turns_out`: the shares its amount turns out to be on, where a split changes them.
    `ts_terms_expected` is -1: none is given. Its `dividend_entitlement` row carries the
    amount after the fact, as `nav_economic` does (5.9.1's table)."""
    _refused(r, held, withholding)
    amount = _after_the_fact(inputs, r.chain_id, held if turns_out is None else turns_out)
    state, _ = _journal.note(
        state,
        "dividend_entitlement",
        r.chain_id,
        session=inputs.session,
        instrument_idx=i,
        amount_minor=amount,
        unrounded=float(amount),
    )
    state = _actions.add_row(state, "entitlement", instrument_idx=i, qty=held,
                             ts_terms_expected=-1, amount_minor=amount)  # fmt: skip
    ids = state.entitlement_event_chain_id
    ids = pa.concat_arrays([ids, pa.array([r.chain_id], ids.type)])
    return dataclasses.replace(state, entitlement_event_chain_id=ids)


def resize(state: AccountState, chain_id: str, then: int | None, ratio: Fraction,
           inputs: SessionInputs) -> AccountState | None:  # fmt: skip
    """The waiting entitlement of `chain_id` in the shares after a split now applied, `then`
    held at its effective start; with no `then`, all its shares are converted, as they count
    another share event's. None where it has no entitlement, its amount booked already."""
    ids = state.entitlement_event_chain_id.to_pylist()
    if chain_id not in ids:
        return None
    k = ids.index(chain_id)
    qty, amount = state.entitlement_qty.copy(), state.entitlement_amount_minor.copy()
    qty[k] = shares_after(int(qty[k]), int(qty[k]) if then is None else then, ratio)
    was, amount[k] = int(amount[k]), _after_the_fact(inputs, chain_id, int(qty[k]))
    state = _changed(state, chain_id, int(state.entitlement_instrument_idx[k]), was,
                     int(amount[k]), inputs.session)  # fmt: skip
    return dataclasses.replace(state, entitlement_qty=qty, entitlement_amount_minor=amount)


def _changed(state: AccountState, chain_id: str, i: int, was: int, now: int,
             session: int) -> AccountState:  # fmt: skip
    """Where an entitlement's amount after the fact becomes another, a `dividend_entitlement`
    row of the change, so that `distributions` holds what `nav_economic` gains."""
    if now == was:
        return state
    return _journal.note(
        state,
        "dividend_entitlement",
        chain_id,
        session=session,
        instrument_idx=i,
        amount_minor=now - was,
        unrounded=float(now - was),
    )[0]


def _public_at(r: Resolution, now: ActionsAt) -> dt.datetime | None:
    """When the amount on a holding became public: its terms time, or a later one of a share
    event of the name that took effect before its ex-date (#915 Decisions, 10), or of the
    version that cancelled it."""
    times = [s.ts_terms for s in now.actions.chains.values()
             if s.kind in _ratios.SPLIT_TYPE and s.instrument_id == r.instrument_id
             and not s.terms_pending and s.ts_effective and r.ts_effective
             and s.ts_effective < r.ts_effective]  # fmt: skip
    return max((t for t in [r.ts_terms, *times] if t is not None), default=None)


def publish(state: AccountState, inputs: SessionInputs, withholding: object = None,
            waits: Callable[[int, dt.datetime], object] = lambda i, ex: False,
) -> AccountState:  # fmt: skip
    """5.6.3 (1)(b): each entitlement whose amount is public by this session's start, that
    instant included, becomes a receivable for its fixed quantity; not one that `waits` for
    a split's terms. One whose dividend is cancelled before its amount is out goes, with no
    row (#1083 Decision 6), where its amount after the fact is 0 too; one whose ex-date moves
    is E18, as a booked one's (Decision 1 (f)); one changed otherwise stops."""
    now, before = inputs.actions, inputs.before
    ids = state.entitlement_event_chain_id.to_pylist()
    if now is None or before is None or not ids:
        return state
    waiting = np.ones(len(ids), np.bool_)
    for k, chain_id in enumerate(ids):
        if state.entitlement_ts_terms_expected[k] >= 0:  # a delisting's: `_delistings.publish`
            continue
        i = int(state.entitlement_instrument_idx[k])
        r, was = now.actions.chains.get(chain_id), before.actions.chains.get(chain_id)
        same = r is not None and _in_effect(r, now) and r.kind in CASH_KINDS
        if same and r and was and _in_effect(was, before):  # as the session before read it
            same = (was.ts_effective, was.kind) == (r.ts_effective, r.kind)
        held = r is not None and r.instrument_id == inputs.instruments[i]
        if held and r and r.status == "cancelled":
            if state.entitlement_amount_minor[k]:  # the data after the fact pays it again
                raise no_rule(r, inputs, _REVIVED, _REVIVED_WHY, "5.3.3a (3) and (7)",
                              _REVIVED_GAP)  # fmt: skip
            waiting[k] = False  # #1083 Decision 6: the entitlement goes, no row and no stop
            continue
        if held and r and was and r.kind == was.kind and r.ts_effective != was.ts_effective:
            raise ex_date_moved(r, inputs)  # Decision 6, as (f)
        if r is None or not same or r.instrument_id != inputs.instruments[i]:
            raise NotImplementedError("a dividend cancelled or changed before its amount: T3.10")
        if not r.terms_pending and not (r.ts_effective and waits(i, r.ts_effective)):
            waiting[k] = False
            qty, known = int(state.entitlement_qty[k]), _public_at(r, now)
            state = book(state, r, i, qty, inputs, withholding, known, entitled=True)
            state = _changed(state, chain_id, i, int(state.entitlement_amount_minor[k]),
                             int(state.receivable_amount_minor[-1]), inputs.session)  # fmt: skip
    names = [f.name for f in dataclasses.fields(state) if f.name.startswith("entitlement_")]
    kept: dict[str, Any] = {}
    for name in names:
        column = getattr(state, name)
        kept[name] = column.filter(pa.array(waiting)) if name.endswith("_id") else column[waiting]
    return dataclasses.replace(state, **kept)
