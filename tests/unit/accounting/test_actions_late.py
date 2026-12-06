"""Spec 5.3.3a (10), 5.6.11: a cash dividend whose first version is known after its ex-date
(#1083, "Cases to cover" row 6). KR, a dividend of 500 won a share, ex-date Monday 2024-04-01,
pay date Friday 04-05, zero costs; the holding at each session's start is given to the loop as
a run gives it; numbers by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Callable
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState, Event
from nexusbt.contracts import ActionsAt, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
FIRST = dt.date(2024, 3, 28)
DAYS = tuple(d for d in (FIRST + dt.timedelta(n) for n in range(60)) if d.weekday() < 5)


def evening(day: str) -> dt.datetime:
    """20:00 in Seoul on `day`: known between two sessions."""
    return dt.datetime.fromisoformat(f"{day}T11:00:00+00:00")


def opened(n: int) -> dt.datetime:
    return dt.datetime(DAYS[n].year, DAYS[n].month, DAYS[n].day, tzinfo=dt.UTC)


def dividend(known: dt.datetime, **more: Any) -> dict[str, Any]:
    """Dividend D: 500 won, ex 04-01, paid 04-05, first known from `known`."""
    return {"event_id": "D", "instrument_id": "X", "kind": "cash_dividend",
            "ts_effective": dt.datetime(2024, 4, 1, tzinfo=dt.UTC), "ts_announced": known,
            "ts_terms_available": known, "status": "effective", "revision_of": None,
            "cash_per_share": 500.0, "pay_date": dt.date(2024, 4, 5), "pay_date_status": None,
            "currency": None, "gross_or_net": None} | more  # fmt: skip


def at(rows: list[dict[str, Any]], n: int) -> ActionsAt:
    return ActionsAt(opened(n), ResolvedActions(resolve(pa.Table.from_pylist(rows),
                                                        opened(n)).chains))  # fmt: skip


def run(rows: list[dict[str, Any]], last: str, qty: int = 100,
        after: dict[str, Callable[[AccountState], AccountState]] | None = None,
        ) -> dict[str, StepResult]:  # fmt: skip
    """The sessions from 03-29 to `last` at 10,000 won, each given the holdings at every
    start so far; `after`: what is done to the state after a session, a trade's holding."""
    held = np.array([qty])
    state = dataclasses.replace(AccountState.start(1, 0), qty=held, sellable_qty=held)
    bar, seen = np.array([10_000.0]), {}
    whole = ResolvedActions(resolve(pa.Table.from_pylist(rows), None).chains)
    starts: list[tuple[int, dt.datetime, Any]] = []
    for n in range(1, DAYS.index(dt.date.fromisoformat(last)) + 1):
        if not starts:
            starts.append((n - 1, opened(n - 1), state.qty.copy()))
        starts.append((n, opened(n), state.qty.copy()))
        inputs = SessionInputs(n, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(rows, n),
                               before=at(rows, n - 1), instruments=("X",), prev_mark=bar,
                               calendar=DAYS, currency="KRW", after_the_fact=whole,
                               held_at_starts=tuple(starts))  # fmt: skip
        result = step_session(state, inputs, SimConfig())
        day = DAYS[n].isoformat()
        seen[day], state = result, result.state
        if after and day in after:
            state = after[day](state)
    return seen


def money(result: StepResult) -> tuple[int, int, tuple[Event, ...]]:
    """The cash, the receivable and the day's money events."""
    return (result.state.cash_minor, int(result.state.receivable_amount_minor.sum()),
            result.entries)  # fmt: skip


SOLD = {"2024-04-02": lambda s: dataclasses.replace(s, qty=np.array([40]),
                                                     sellable_qty=np.array([40]))}  # fmt: skip


def test_late_discovered_event_uses_effective_holding() -> None:
    # Row 6: 100 shares at the start of 04-01, 60 sold on 04-02, the dividend first known on
    # 04-10's evening, after its pay date: at the start of 04-11, 50,000 booked on the 100
    # shares of the ex-date, not 20,000 on the 40 held, and paid at once.
    seen = run([dividend(evening("2024-04-10"))], "2024-04-11", after=SOLD)
    assert money(seen["2024-04-10"]) == (0, 0, ())
    assert money(seen["2024-04-11"]) == (50_000, 0, (Event("distributions", 50_000),))
    assert seen["2024-04-11"].state.booked_qty.tolist() == [100]


def test_late_discovered_before_its_pay_date() -> None:
    # Known 04-02's evening: booked at the start of 04-03 on the 100 shares, paid 04-05.
    seen = run([dividend(evening("2024-04-02"))], "2024-04-05", after=SOLD)
    assert money(seen["2024-04-03"]) == (0, 50_000, (Event("distributions", 50_000),))
    assert money(seen["2024-04-05"])[:2] == (50_000, 0)


def test_late_discovered_with_its_amount_to_come() -> None:
    # Announced 04-02, its amount out on 04-08: an entitlement on 100 shares from 04-03,
    # booked when the amount is out, paid then (its pay date passed).
    late = dividend(evening("2024-04-02"), ts_terms_available=evening("2024-04-08"))
    seen = run([late], "2024-04-09", after=SOLD)
    assert seen["2024-04-03"].state.entitlement_qty.tolist() == [100]
    assert money(seen["2024-04-09"])[:2] == (50_000, 0)


def test_late_discovered_on_a_name_not_held_at_its_ex_date() -> None:
    # Nothing held at the start of 04-01, 100 bought since: nothing booked.
    hundred = np.array([100])
    bought = {"2024-04-01": lambda s: dataclasses.replace(s, qty=hundred, sellable_qty=hundred)}
    seen = run([dividend(evening("2024-04-02"))], "2024-04-05", qty=0, after=bought)
    assert [money(seen[d]) for d in ("2024-04-03", "2024-04-05")] == [(0, 0, ())] * 2


@pytest.mark.parametrize(("qty", "paid"), [(0, 0), (100, 50_000)])
def test_late_discovered_with_its_ex_date_before_the_run(qty: int, paid: int) -> None:
    # Ex-date Wednesday 03-27, before the run's first start (03-28), first known 04-02, 100
    # bought on 03-29: on the run's first holding (`held_at_starts`: before the run, its
    # first holding), nothing where it held nothing, else 50,000 paid on 04-05.
    before = dividend(evening("2024-04-02"), ts_effective=dt.datetime(2024, 3, 27, tzinfo=dt.UTC))
    hundred = np.array([100])
    bought = {"2024-03-29": lambda s: dataclasses.replace(s, qty=hundred, sellable_qty=hundred)}
    seen = run([before], "2024-04-05", qty=qty, after=bought)
    assert money(seen["2024-04-05"])[:2] == (paid, 0)
