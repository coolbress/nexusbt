"""Spec 5.6.12's spin-off in the session loop (#1084): the cases G-115 leaves."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._journal import KINDS
from nexusbt.contracts import (
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    ResolvedActions,
    SessionInputs,
    UnsupportedCorporateActionError,
)
from nexusbt.data import unvalued_lines
from nexusbt.execution import SimConfig, step_session
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
MONDAY = dt.datetime(2024, 4, 1, tzinfo=dt.UTC)
OPENS = (MONDAY - dt.timedelta(days=3), MONDAY, MONDAY + dt.timedelta(days=1))


def spin(qty: int, s_qty: int = 0, late: bool = False, held_then: int | None = None,
         names: tuple[str, ...] = ("X", "S"), **terms: Any) -> AccountState:  # fmt: skip
    """Monday's start, `qty` shares of X and `s_qty` of S at an average 8,000, X's spin-off
    into S effective then, 1 new for 4 old (first known an hour after, with `late`, read on
    Tuesday, `held_then` held at Monday's start); `terms` the event row's other cells."""
    known = MONDAY + dt.timedelta(hours=1) if late else MONDAY - dt.timedelta(days=30)
    row = {"event_id": "SP", "instrument_id": "X", "kind": "spinoff", "status": "effective",
           "ts_effective": MONDAY, "ts_announced": known, "ts_terms_available": known,
           "revision_of": None, "new_instrument_id": "S", "ratio_num": 1, "ratio_den": 4,
           "ratio_new_per_old": 0.25} | terms  # fmt: skip
    table, day, n = pa.Table.from_pylist([row]), 2 if late else 1, len(names)

    def at(k: int) -> ActionsAt:
        return ActionsAt(OPENS[k], ResolvedActions(resolve(table, OPENS[k]).chains))

    shares = np.array([qty, s_qty][:n])
    then = np.array([qty if held_then is None else held_then, s_qty][:n])
    bar = np.array([10_000.0, 8_000.0][:n])
    inputs = SessionInputs(day, bar, bar, bar, np.ones(n, np.int64), 0, actions=at(day),
                           before=at(day - 1), instruments=names, prev_mark=bar,
                           calendar=tuple(d.date() for d in OPENS), currency="KRW",
                           held_at_starts=((0, OPENS[0], then), (1, OPENS[1], then)),
                           past_prices=((0, bar, bar),))  # fmt: skip
    state = dataclasses.replace(AccountState.start(n, 0), qty=shares, sellable_qty=shares,
                                avg_cost=np.array([9_000.0, 8_000.0][:n]))  # fmt: skip
    return step_session(state, inputs, SimConfig()).state


def changes(state: AccountState) -> list[tuple[str, int, int]]:
    return [(KINDS[k], j, q) for k, j, q in zip(state.journal_kind.tolist(),
            state.journal_instrument_idx.tolist(), state.journal_qty_delta.tolist(),
            strict=True)]  # fmt: skip


def test_spinoff_cases() -> None:
    # 101 shares: 25 of S, the quarter dropped with no cash (Decisions, 18); X keeps its cost,
    # S's shares cost 0 (Decisions, 17) and are sellable at once.
    s = spin(101)
    assert (s.qty.tolist(), s.sellable_qty.tolist(), s.cash_minor) == ([101, 25], [101, 25], 0)
    assert s.avg_cost.tolist() == [9_000.0, 0.0]
    assert changes(s) == [("share_change", 1, 25)]
    # S already held, 10 at 8,000: 35 at 80,000 / 35.
    s = spin(100, s_qty=10)
    assert (s.qty[1], s.avg_cost[1]) == (35, pytest.approx(80_000 / 35))
    # A short: a short of S, nothing sellable.
    s = spin(-101)
    assert (s.qty.tolist(), s.sellable_qty.tolist()) == ([-101, -25], [-101, 0])
    # 3 shares give none: nothing booked.
    assert changes(spin(3)) == []
    # Learned late: the holding at Monday's start, 50, gives 12.
    assert spin(80, late=True, held_then=50).qty.tolist() == [80, 12]
    # Not held: nothing.
    assert changes(spin(0)) == []


def test_spinoff_stops() -> None:
    # Without ratio_new_per_old: 5.6.12's unsupported event, E12 under `fail`.
    with pytest.raises(UnsupportedCorporateActionError) as bare:
        spin(100, ratio_new_per_old=None, ratio_num=None, ratio_den=None)
    assert str(bare.value).splitlines()[4] == (
        "  why    a spinoff without new_instrument_id or ratio_new_per_old gives no shares the"
        " engine can count")  # fmt: skip
    # The new instrument not in the market: E13.
    with pytest.raises(AccountingDataError) as missing:
        spin(100, names=("X",))
    why = str(missing.value).splitlines()[4]
    assert why.startswith("  why    a held spin-off gives the new instrument's shares")
    # S held short against a long X: E18.
    with pytest.raises(CapabilityError, match="into S, held short"):
        spin(100, s_qty=-10)


def test_unvalued_lines() -> None:
    assert unvalued_lines(0, 0) == []
    assert unvalued_lines(2, 1) == [
        "E30 2 spun-off holdings were valued at 0 before their first bar, for 1 session"
        " (unvalued_holdings 1)"]  # fmt: skip
