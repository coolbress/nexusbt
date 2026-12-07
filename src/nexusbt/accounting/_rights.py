"""Spec 5.6.12's rights offering (`rights_issue`): under `[corporate_actions] rights = "lapse"`
the rights are neither exercised nor sold, the holding is unchanged, and a `rights_lapsed` row
records their estimated value, which is not put into the account; under `"fail"` a held one
is E12. And its unsupported events (`exchange_offer`, `other`): E12 on a holding, or under
`unsupported = "cash_at_adjustment"` the cash of the price adjustment (#1084)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math

import numpy as np

from nexusbt.accounting import _journal, _mergers, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import Resolution, SessionInputs, UnsupportedCorporateActionError


def lapse(state: AccountState, inputs: SessionInputs, i: int, chain: str, r: Resolution,
          held: int, late: dt.datetime | None = None) -> AccountState:  # fmt: skip
    """`held` shares of `i` keep their quantity (share factor 1), and one `rights_lapsed` row
    records `q x prev_close x (1 - price_factor)`, rounded once, which feeds no line of the
    bridge (5.9.1); `late` the effective time of one first known after it, whose price is the
    last before then (`_mergers.last_price`). Without a price factor or a price the row's
    amount is 0 and its unrounded value NaN: the estimate is not known."""
    factor = r.effects.price_factor
    price = _mergers.last_price(inputs, i, late)
    unrounded = math.nan
    if factor is not None and math.isfinite(price) and price > 0:
        unrounded = held * price * (1 - factor) * 10.0**inputs.minor_unit
    minor = int(_state.round_minor(np.array([unrounded]))[0]) if math.isfinite(unrounded) else 0
    state, _ = _journal.note(state, "rights_lapsed", chain, session=inputs.session,
                             instrument_idx=i, amount_minor=minor,
                             unrounded=unrounded)  # fmt: skip
    return state


def approximate(state: AccountState, inputs: SessionInputs, i: int, chain: str,
                r: Resolution, held: int,
                late: dt.datetime | None = None) -> AccountState:  # fmt: skip
    """`[corporate_actions] unsupported = "cash_at_adjustment"` on `held` shares of `i`: cash
    `q x prev_close x (1 - price_factor)`, rounded once, in this session, one `approximated`
    row, a line of `distributions` (5.6.12, 5.9.1); the holding is not changed. `late` as
    `lapse` reads it. Without a price factor or a price the policy cannot be used: E12."""
    factor, price = r.effects.price_factor, _mergers.last_price(inputs, i, late)
    if factor is None or not (math.isfinite(price) and price > 0):
        what = "its price_factor is null" if factor is None else "it has no price before it"
        raise unsupported(
            inputs, i, chain, r, held, f"[corporate_actions] unsupported = 'cash_at_adjustment'"
            f" pays q x prev_close x (1 - price_factor), and {what}",
            "ask the producer for price_factor, or exclude the security from the universe"
            " before it", column="price_factor")  # fmt: skip
    unrounded = held * price * (1 - factor) * 10.0**inputs.minor_unit
    minor = int(_state.round_minor(np.array([unrounded]))[0])
    state = dataclasses.replace(state, cash_minor=state.cash_minor + minor)
    state, _ = _journal.note(state, "approximated", chain, session=inputs.session,
                             instrument_idx=i, amount_minor=minor,
                             unrounded=unrounded)  # fmt: skip
    return state


def unsupported(inputs: SessionInputs, i: int, chain: str, r: Resolution, held: int,
                why: str, fix: str,
                column: str = "kind") -> UnsupportedCorporateActionError:  # fmt: skip
    """E12 of event `r` on `held` shares of `i` (5.6.12): the instrument is neither dropped
    nor kept as it was; `column` the one the stop is about."""
    name, kind = inputs.instruments[i], str(r.kind)
    day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
    article = "an" if kind[:1] in "aeiou" else "a"
    return UnsupportedCorporateActionError(
        what=f"{name} has {article} {kind} ({chain}) taking effect on {day} while held"
             f" ({held} shares)",
        where=f"table corporate_actions, key event_id={r.event_id}, column {column}",
        why=why, fix=fix, more="spec 5.6.12; 6.6 E12",
        layer=f"data — corporate_actions / column {column}", subject="corporate_actions",
    )  # fmt: skip
