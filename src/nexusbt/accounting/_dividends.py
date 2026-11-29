"""A cash dividend at a session's start (spec 5.6.11): where its amount is known by the
ex-date, a receivable for the holding at the previous close, which `_actions.pay` pays."""

from __future__ import annotations

import bisect
import datetime as dt
import math
from collections.abc import Mapping

import numpy as np

from nexusbt.accounting import _actions, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import ActionsAt, CapabilityError, Resolution

#: The receivables table's `kind` of a cash dividend (4.6).
CASH_DIVIDEND = 2
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def taking_effect(now: ActionsAt, before: ActionsAt) -> list[tuple[str, Resolution]]:
    """The cash dividend chains, by chain id, that have effect at `now`'s session start and had
    none at `before`'s, those whose terms are still unpublished included (5.3.3a (3), (4))."""

    return [(chain_id, r) for chain_id, r in now.actions.chains.items()
            if r.kind == "cash_dividend" and r.effective and r.ts_effective is not None
            and r.ts_effective <= now.ts_open
            and not _actions._applies(before.actions.chains.get(chain_id), before)]  # fmt: skip


def book(state: AccountState, r: Resolution, i: int, held: int, minor_unit: int, *,
         session: int, calendar: tuple[dt.date, ...], currency: str | None = None,
         withholding: object = None) -> AccountState:  # fmt: skip
    """The dividend `r` on `held` shares of instrument `i`, on the holding at the previous
    close, at the ex-date's session: a receivable of `held x D`, rounded once and 0 included,
    to be paid at the first session on or after the pay date. A pay date before the ex-date is
    paid in this session (5.6.11); its `pay_before_ex` count and E30 are not written yet."""
    if r.terms_pending:
        raise NotImplementedError("a cash dividend whose amount is not yet published: T3.10a")
    if held < 0:
        raise NotImplementedError("a cash dividend on a short holding: 5.6.11's obligation")
    effects = r.effects
    rates = withholding.values() if isinstance(withholding, Mapping) else (withholding,)
    if effects.gross_or_net != "net" and any(rate not in (None, 0) for rate in rates):
        raise CapabilityError(
            what="a cash dividend with a withholding other than 0 is not built yet",
            where=f"[dividends] withholding, on dividend {r.chain_id} of {r.instrument_id}",
            why="5.6.11 books q x D x (1 - withholding); the amount before tax is too much",
            fix="leave [dividends] withholding out of the config: it is 0 in every market",
            more="spec 5.6.11 and 6.6 E18; tickets T3.10 and T3.23",
            layer="config — [dividends] withholding")  # fmt: skip
    cash = effects.cash_per_share
    if cash is None or not (math.isfinite(cash) and cash >= 0):
        raise NotImplementedError(f"a cash dividend whose cash_per_share is {cash}")
    if effects.pay_date is None or effects.pay_date_status not in (None, "observed", "estimated"):
        raise NotImplementedError(f"a cash dividend's pay date {effects.pay_date}"
                                  f" ({effects.pay_date_status}): T3.10")  # fmt: skip
    if effects.currency is not None and effects.currency != currency:  # as #914 Decisions, 20
        raise NotImplementedError(f"a cash dividend's cash in {effects.currency}, not {currency}")
    if session >= len(calendar) or r.ts_terms is None:
        raise AssertionError("a cash dividend without the calendar or its terms time")
    amount = _state.round_minor(np.array([held * cash * 10.0**minor_unit]))
    # no session on or after it: the position after the last one, never reached
    paid = max(bisect.bisect_left(calendar, effects.pay_date), session)
    return _actions.owe(state, kind=CASH_DIVIDEND, instrument_idx=i, amount_minor=amount[0],
                        pay_session=paid, estimated=effects.pay_date_status == "estimated",
                        ts_known=(r.ts_terms - _EPOCH) // dt.timedelta(microseconds=1))  # fmt: skip
