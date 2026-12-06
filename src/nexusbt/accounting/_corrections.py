"""A later version of a cash distribution booked on a holding (spec 5.3.3a (7), 5.6.11
"Corrections and cancellations"; #1083 Decision 1 (a), (e)): at each session's start, the
money the version the resolver gives now makes on the holding of the ex-date, against what
is booked. Another amount, a cancellation, a status without effect, or another `gross_or_net`
is one `action_correction` entry of the difference: a receivable correction before payment,
a cash correction after it. Past entries stay (INV-16). Another settlement moves no money
(Decision 1 (b), (c)): an unpaid receivable is paid by the newer date; after payment the
change is counted. Another ex-date stops with E18 (Decision 1 (f)). A split learned after the
ex-date of a dividend booked on the shares before it moves the booked holding to the shares
after it, and the money with it (5.3.3a (7), (10))."""

from __future__ import annotations

import dataclasses
import datetime as dt
from fractions import Fraction

import numpy as np

from nexusbt.accounting import _actions, _dividends, _journal
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import Resolution, SessionInputs

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
_CHANGED = "a version that changes after it took effect: 5.3.3a (7)"


def follow(state: AccountState, inputs: SessionInputs, withholding: object) -> AccountState:
    """Each booked chain as the resolver gives it at this session's start. A version waiting
    for its terms again leaves what is booked until they are out (5.3.3a (4)); a change of the
    name or the kind stops, as before this ticket, and one of the ex-date with E18."""
    now, before = inputs.actions, inputs.before
    if now is None or not len(state.booked_qty):
        return state
    for k, chain in enumerate(state.booked_event_chain_id.to_pylist()):
        r, i = now.actions.chains.get(chain), int(state.booked_instrument_idx[k])
        was = None if before is None else before.actions.chains.get(chain)
        if r is None or r.instrument_id != inputs.instruments[i] or (
                was is not None and was.kind != r.kind):  # fmt: skip
            raise NotImplementedError(_CHANGED)
        if r.terms_pending:
            continue
        target = 0
        if r.effective:
            if r.ts_effective is None or _micros(r.ts_effective) != state.booked_ts_effective[k]:
                raise _dividends.ex_date_moved(r, inputs)
            gross, _, withheld = _dividends.money(r, int(state.booked_qty[k]), inputs,
                                                  withholding)  # fmt: skip
            target = gross - withheld
            state = _settle(state, k, r, inputs)
        state = _correct(state, k, r, target, inputs)
    return state


def _settle(state: AccountState, k: int, r: Resolution, inputs: SessionInputs) -> AccountState:
    """The booked chain `k` under `r`'s settlement (Decision 1 (b), (c)): unpaid, its
    receivable is paid at the first session on or after the newer pay date, not before this
    one; paid, nothing moves and the change is counted. No money is booked either way."""
    day, status = _dividends.settlement(r)
    if (day, status) == (int(state.booked_pay_date[k]), int(state.booked_pay_status[k])):
        return state
    dates, codes = state.booked_pay_date.copy(), state.booked_pay_status.copy()
    dates[k], codes[k] = day, status
    state = dataclasses.replace(state, booked_pay_date=dates, booked_pay_status=codes)
    if state.booked_paid[k]:
        moved = state.booked_paid_moved.copy()
        moved[k] += 1
        return dataclasses.replace(state, booked_paid_moved=moved)
    standing = _standing(state, r.chain_id)
    if not standing:  # a cancellation took it away: a receivable again takes the newer date
        return state
    sessions, estimated = state.receivable_pay_session.copy(), state.receivable_estimated.copy()
    sessions[standing[0]] = _dividends.pay_session(r, inputs)
    estimated[standing[0]] = r.effects.pay_date_status == "estimated"
    return dataclasses.replace(state, receivable_pay_session=sessions,
                               receivable_estimated=estimated)  # fmt: skip


def _standing(state: AccountState, chain: str) -> list[int]:
    """The positions of the receivables `chain` booked: none, or one."""
    ids = state.journal_event_chain_id.to_pylist()
    standing = [n for n, j in enumerate(state.receivable_journal_row.tolist()) if ids[j] == chain]
    if len(standing) > 1:
        raise AssertionError(  # pragma: no cover - a second only once the first is gone
            f"{chain}: more than one receivable"
        )
    return standing


def resplit(state: AccountState, chain_id: str, then: int | None, ratio: Fraction,
            inputs: SessionInputs, withholding: object) -> AccountState | None:  # fmt: skip
    """The booked dividend `chain_id` on the shares after a split applied late that took
    effect before its ex-date: `then` held at the split's effective start, or with no `then`
    all its shares converted (as `_dividends.resize` does an entitlement), and one correction
    of its money on them. None where it is not booked."""
    ids = state.booked_event_chain_id.to_pylist()
    if chain_id not in ids or inputs.actions is None:
        return None
    k, r = ids.index(chain_id), inputs.actions.actions.chains[chain_id]
    held = int(state.booked_qty[k])
    qty = state.booked_qty.copy()
    qty[k] = _dividends.shares_after(held, held if then is None else then, ratio)
    state = dataclasses.replace(state, booked_qty=qty)
    gross, _, withheld = _dividends.money(r, int(qty[k]), inputs, withholding)
    return _correct(state, k, r, gross - withheld, inputs)


def _micros(at: dt.datetime) -> int:
    return (at - _EPOCH) // dt.timedelta(microseconds=1)


def _correct(state: AccountState, k: int, r: Resolution, target: int,
             inputs: SessionInputs) -> AccountState:  # fmt: skip
    """The booked chain `k`, its money now `target`: an `action_correction` row of the
    difference, known at this session's start, on its standing receivable, which a version
    without effect removes; on the cash where it is paid; or, where a cancellation removed it
    before payment, a receivable again, paid by the version's pay date."""
    diff = target - int(state.booked_amount_minor[k])
    if diff == 0:
        return state
    chain, i = r.chain_id, int(state.booked_instrument_idx[k])
    known = _micros(inputs.actions.ts_open) if inputs.actions else -1
    state, row = _journal.note(state, "action_correction", chain, session=inputs.session,
                               instrument_idx=i, amount_minor=diff, unrounded=float(diff),
                               ts_known=known)  # fmt: skip
    amounts = state.booked_amount_minor.copy()
    amounts[k] = target
    state = dataclasses.replace(state, booked_amount_minor=amounts)
    standing = _standing(state, chain)
    if standing:
        owed = state.receivable_amount_minor.copy()
        owed[standing[0]] += diff
        state = dataclasses.replace(state, receivable_amount_minor=owed)
        if r.effective:
            return state
        kept = np.ones(len(owed), np.bool_)
        kept[standing[0]] = False
        return dataclasses.replace(state, **{f.name: getattr(state, f.name)[kept]
                                             for f in dataclasses.fields(state)
                                             if f.name.startswith("receivable_")})  # fmt: skip
    if state.booked_paid[k]:
        return dataclasses.replace(state, cash_minor=state.cash_minor + diff)
    return _actions.add_row(state, "receivable", kind=_dividends.CASH_KINDS[r.kind or ""],
                            instrument_idx=i, amount_minor=diff,
                            pay_session=_dividends.pay_session(r, inputs),
                            estimated=r.effects.pay_date_status == "estimated",
                            ts_known=known, journal_row=row)  # fmt: skip
