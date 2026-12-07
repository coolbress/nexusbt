"""Spec 5.6.12's rights offering in the session loop (#1084): the cases G-26 and G-47 leave."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._journal import KINDS
from nexusbt.api._record import rights_lapsed
from nexusbt.contracts import (
    ActionsAt,
    CapabilityError,
    ResolvedActions,
    SessionInputs,
    UnsupportedCorporateActionError,
    UnsupportedPolicy,
)
from nexusbt.execution import SimConfig, step_session
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
MONDAY = dt.datetime(2024, 4, 1, tzinfo=dt.UTC)
OPENS = (MONDAY - dt.timedelta(days=3), MONDAY, MONDAY + dt.timedelta(days=1))


def lapse(qty: int, late: bool = False, held_then: int | None = None,
          config: SimConfig | None = None, prev: float = 10_000.0, starts: bool = True,
          **terms: Any) -> AccountState:  # fmt: skip
    """Monday's start, `qty` shares of X and a rights offering of X effective then, price
    factor 0.9, Friday's close `prev` (first known an hour after, with `late`, read on
    Tuesday at a close of 8,000, `held_then` held at Monday's start; no start given without
    `starts`); `terms` the event row's other cells."""
    known = MONDAY + dt.timedelta(hours=1) if late else MONDAY - dt.timedelta(days=30)
    row = {"event_id": "R", "instrument_id": "X", "kind": "rights_issue", "status": "effective",
           "ts_effective": MONDAY, "ts_announced": known, "ts_terms_available": known,
           "revision_of": None, "price_factor": 0.9} | terms  # fmt: skip
    table, day = pa.Table.from_pylist([row]), 2 if late else 1

    def at(n: int) -> ActionsAt:
        return ActionsAt(OPENS[n], ResolvedActions(resolve(table, OPENS[n]).chains))

    shares = np.array([qty])
    then = np.array([qty if held_then is None else held_then])
    friday = np.array([prev])
    bar = np.array([8_000.0]) if late else friday
    given = ((0, OPENS[0], then), (1, OPENS[1], then)) if starts else ()
    inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(day),
                           before=at(day - 1), instruments=("X",), prev_mark=bar,
                           calendar=tuple(d.date() for d in OPENS), currency="KRW",
                           held_at_starts=given,
                           past_prices=((0, friday, friday),))  # fmt: skip
    state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    return step_session(state, inputs, config or SimConfig()).state


def rows(state: AccountState) -> list[tuple[str, int, float]]:
    return [(KINDS[k], a, u) for k, a, u in zip(state.journal_kind.tolist(),
            state.journal_amount_minor.tolist(), state.journal_amount_unrounded.tolist(),
            strict=True)]  # fmt: skip


def test_rights_lapse_cases() -> None:
    # Not held: nothing recorded.
    assert rows(lapse(0)) == []
    # Learned late: the holding at Monday's start, 50, at Friday's 10,000: 50,000.
    s = lapse(80, late=True, held_then=50)
    assert (s.qty.tolist(), [r[:2] for r in rows(s)]) == ([80], [("rights_lapsed", 50_000)])
    # No price factor: the lapse is recorded, its estimate not known.
    none = lapse(100, price_factor=None)
    ((kind, amount, unrounded),) = rows(none)
    assert (kind, amount, math.isnan(unrounded)) == ("rights_lapsed", 0, True)
    assert rights_lapsed(none, "KRW", 0) == [
        "rights of rights offerings lapsed ([corporate_actions] rights = 'lapse'): 1,"
        " estimated value 0 KRW, estimated value unknown: 1"]  # fmt: skip
    assert rights_lapsed(lapse(0), "KRW", 0) == []  # none lapsed: no sentence


def test_rights_of_a_short_holding_stop() -> None:
    with pytest.raises(CapabilityError) as short:
        lapse(-100)
    assert str(short.value).splitlines()[2:7:2] == [
        "  what   a held rights_issue of a short holding is not built yet",
        "  why    a short owes the rights to its lender, an obligation the engine does not"
        " book yet",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    # The loop's `Feed` gives every start; a caller that gives none breaks its contract.
    with pytest.raises(AssertionError, match="no holding of its effective start"):
        lapse(100, late=True, starts=False)


CASH = SimConfig(unsupported=UnsupportedPolicy.CASH_AT_ADJUSTMENT)


def test_unsupported_events_cases() -> None:
    # 4.6: a name change or a par change has no accounting effect, held or not.
    for kind in ("name_change", "par_change"):
        assert rows(lapse(100, kind=kind)) == []
    # `other` under `cash_at_adjustment`, learned late: the holding at Monday's start, 50,
    # at Friday's 10,000, x 0.1: 50,000 of cash, the holding unchanged.
    s = lapse(80, late=True, held_then=50, config=CASH, kind="other")
    assert (s.qty.tolist(), s.cash_minor) == ([80], 50_000)
    assert [r[:2] for r in rows(s)] == [("approximated", 50_000)]
    # A short pays it.
    assert lapse(-100, config=CASH, kind="other").cash_minor == -100_000
    # No price before it: the policy cannot be used (E12).
    with pytest.raises(UnsupportedCorporateActionError, match="it has no price before it"):
        lapse(100, prev=math.nan, config=CASH, kind="exchange_offer")
    # A kind outside TDS 5.6's list, which the checker refuses: no pass books it.
    with pytest.raises(AssertionError, match="R: a bogus that no pass books"):
        lapse(100, kind="bogus")
    # `other` held under `fail`: its article.
    with pytest.raises(UnsupportedCorporateActionError, match="X has an other \\(R\\)"):
        lapse(100, kind="other")
