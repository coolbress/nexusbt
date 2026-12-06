"""Spec 5.3.3a (7), 5.6.11: a later version of a booked cash dividend (#1083 Decision 1 (a),
(e)), the rows of the issue's "Cases to cover" that no golden case holds. KR, 100 shares held
at the close of Friday 2024-03-29, 500 won a share, ex-date Monday 04-01, pay date Friday
04-05, zero costs, unless a test says otherwise; numbers by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Callable
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState, Event
from nexusbt.accounting._dividends import estimated_used
from nexusbt.contracts import ActionsAt, CapabilityError, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
FIRST = dt.date(2024, 3, 28)
DAYS = tuple(d for d in (FIRST + dt.timedelta(n) for n in range(100)) if d.weekday() < 5)
EARLY = dt.datetime(2024, 3, 1, tzinfo=dt.UTC)


def evening(day: str) -> dt.datetime:
    """20:00 in Seoul on `day`: known between two sessions."""
    return dt.datetime.fromisoformat(f"{day}T11:00:00+00:00")


def version(n: int, known: dt.datetime = EARLY, **more: Any) -> dict[str, Any]:
    """The `n`th version of dividend D: 500 won, ex 04-01, paid 04-05, known from `known`."""
    return {"event_id": f"D{n}", "instrument_id": "X", "kind": "cash_dividend",
            "ts_effective": dt.datetime(2024, 4, 1, tzinfo=dt.UTC), "ts_announced": known,
            "ts_terms_available": known, "status": "effective",
            "revision_of": "D0" if n else None, "cash_per_share": 500.0,
            "pay_date": dt.date(2024, 4, 5), "pay_date_status": None, "currency": None,
            "gross_or_net": None} | more  # fmt: skip


def at(rows: list[dict[str, Any]], n: int) -> ActionsAt:
    opened = dt.datetime(DAYS[n].year, DAYS[n].month, DAYS[n].day, tzinfo=dt.UTC)
    return ActionsAt(opened, ResolvedActions(resolve(pa.Table.from_pylist(rows), opened).chains))


def run(rows: list[dict[str, Any]], last: str, qty: int = 100,
        after: dict[str, Callable[[AccountState], AccountState]] | None = None,
        config: SimConfig | None = None) -> dict[str, StepResult]:  # fmt: skip
    """The sessions from 03-29 to `last` through the loop at 10,000 won; `after`: what is
    done to the state after a session, a trade's holding."""
    held = np.array([qty])
    state = dataclasses.replace(AccountState.start(1, 0), qty=held, sellable_qty=held)
    bar, seen = np.array([10_000.0]), {}
    whole = ResolvedActions(resolve(pa.Table.from_pylist(rows), None).chains)
    for n in range(1, DAYS.index(dt.date.fromisoformat(last)) + 1):
        inputs = SessionInputs(n, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(rows, n),
                               before=at(rows, n - 1), instruments=("X",), prev_mark=bar,
                               calendar=DAYS, currency="KRW", after_the_fact=whole)  # fmt: skip
        result = step_session(state, inputs, config or SimConfig())
        day = DAYS[n].isoformat()
        seen[day], state = result, result.state
        if after and day in after:
            state = after[day](state)
    return seen


def money(result: StepResult) -> tuple[int, int, tuple[Event, ...]]:
    """The cash, the receivable and the day's money events."""
    return (result.state.cash_minor, int(result.state.receivable_amount_minor.sum()),
            result.entries)  # fmt: skip


def corrections(seen: dict[str, StepResult]) -> dict[str, int]:
    """The sessions with an `action_corrections` line, and its amount."""
    return {day: e.amount_minor for day, r in seen.items() for e in r.entries
            if e.kind == "action_corrections"}  # fmt: skip


def test_amended_while_the_receivable_stands() -> None:
    # Row 2: 450 known Wednesday 04-03 evening: on 04-04 the receivable is 45,000 by one
    # correction of -5,000; on 04-05 the cash is 45,000 and no line moves.
    seen = run([version(0), version(1, evening("2024-04-03"), cash_per_share=450.0)], "2024-04-05")
    assert money(seen["2024-04-04"]) == (0, 45_000, (Event("action_corrections", -5_000),))
    assert money(seen["2024-04-05"]) == (45_000, 0, ())


def test_cancelled_after_it_was_paid() -> None:
    # Row 3: paid 50,000 on 04-05, `cancelled` known 05-01: on 05-02 the cash falls by 50,000
    # once, and no receivable is reversed.
    seen = run([version(0), version(1, evening("2024-05-01"), status="cancelled")], "2024-05-03")
    assert money(seen["2024-05-02"]) == (0, 0, (Event("action_corrections", -50_000),))
    assert corrections(seen) == {"2024-05-02": -50_000}


def test_a_second_revision_is_against_what_is_booked() -> None:
    # Row 4: 500 -> 450 (known 05-01) -> 480 (known 06-03): -5,000, then +3,000, not -2,000.
    rows = [version(0), version(1, evening("2024-05-01"), cash_per_share=450.0),
            version(2, evening("2024-06-03"), cash_per_share=480.0)]  # fmt: skip
    seen = run(rows, "2024-06-05")
    assert corrections(seen) == {"2024-05-02": -5_000, "2024-06-04": 3_000}
    assert seen["2024-06-05"].state.cash_minor == 48_000
    # A cancellation that is undone: cancelled 04-12, `effective` again 04-18 at 500, paid
    # 04-26: -50,000 on 04-15, +50,000 on 04-19, and the 50,000 paid on 04-26.
    paid = dt.date(2024, 4, 26)
    rows = [version(0, pay_date=paid),
            version(1, evening("2024-04-12"), status="cancelled", pay_date=paid),
            version(2, evening("2024-04-18"), pay_date=paid)]  # fmt: skip
    seen = run(rows, "2024-04-26")
    assert corrections(seen) == {"2024-04-15": -50_000, "2024-04-19": 50_000}
    assert [money(seen[d])[:2] for d in ("2024-04-15", "2024-04-19", "2024-04-25", "2024-04-26")
            ] == [(0, 0), (0, 50_000), (0, 50_000), (50_000, 0)]  # fmt: skip


@pytest.mark.parametrize("now", [0, 150])
def test_the_correction_is_on_the_ex_dates_holding(now: int) -> None:
    # Row 5: 100 shares at the ex-date, all sold on 04-10 (or 50 more bought), 450 known
    # 05-01: still -5,000, not 0 nor -7,500.
    rows = [version(0), version(1, evening("2024-05-01"), cash_per_share=450.0)]
    trade = {
        "2024-04-10": lambda s: dataclasses.replace(
            s, qty=np.array([now]), sellable_qty=np.array([now])
        )
    }
    assert corrections(run(rows, "2024-05-02", after=trade)) == {"2024-05-02": -5_000}


def test_a_currency_or_gross_or_net_that_changes() -> None:
    # Row 10: `currency` KRW -> USD at 0.40 a share known 05-01: the run stops, as before.
    usd = [version(0), version(1, evening("2024-05-01"), cash_per_share=0.4, currency="USD")]
    with pytest.raises(NotImplementedError, match="cash in USD, not KRW"):
        run(usd, "2024-05-02")
    # `gross_or_net` gross -> net under withholding 0: both are 50,000, no entry, no stop.
    net = [version(0, gross_or_net="gross"), version(1, evening("2024-05-01"), gross_or_net="net")]
    seen = run(net, "2024-05-03")
    assert (corrections(seen), seen["2024-05-03"].state.cash_minor) == ({}, 50_000)


def test_a_withheld_dividend_corrected() -> None:
    # 15.4% withheld: 42,300 booked; 450 a share is 45,000 less 6,930, 38,070: -4,230. A
    # version whose tax is in part of a won, 502 a share's 7,730.8, stops (#1083 Decision 2).
    taxed = SimConfig(withholding=0.154)
    rows = [version(0), version(1, evening("2024-05-01"), cash_per_share=450.0)]
    seen = run(rows, "2024-05-02", config=taxed)
    assert (corrections(seen), seen["2024-05-02"].state.cash_minor) == (
        {"2024-05-02": -4_230}, 38_070)  # fmt: skip
    odd = [version(0), version(1, evening("2024-05-01"), cash_per_share=502.0)]
    with pytest.raises(Exception, match="withholding other than 0 is not built yet"):
        run(odd, "2024-05-02", config=taxed)


def test_an_amount_to_come_is_corrected_once_it_is_out() -> None:
    # 5.3.3a (4): a version known 04-03 whose amount is out on 04-08 leaves the booked
    # 50,000 until then; at the start of 04-09, 450 a share corrects it by -5,000.
    pending = version(1, evening("2024-04-03"), cash_per_share=450.0,
                      ts_terms_available=evening("2024-04-08"))  # fmt: skip
    seen = run([version(0), pending], "2024-04-09")
    assert corrections(seen) == {"2024-04-09": -5_000}


def test_a_new_pay_date_before_payment() -> None:
    # Row 8, Decision 1 (b): the same amount, a new pay date known 04-03: no correction, no
    # cash on 04-05, the 50,000 at the new date's session.
    later = run([version(0), version(1, evening("2024-04-03"), pay_date=dt.date(2024, 4, 12))],
                "2024-04-12")  # fmt: skip
    assert corrections(later) == {}
    assert money(later["2024-04-05"]) == (0, 50_000, ())
    assert [money(later[d])[:2] for d in ("2024-04-11", "2024-04-12")] == [
        (0, 50_000), (50_000, 0)]  # fmt: skip
    # Saturday 04-13: paid at the first session on or after it, Monday 04-15.
    saturday = run([version(0), version(1, evening("2024-04-03"),
                                         pay_date=dt.date(2024, 4, 13))], "2024-04-15")  # fmt: skip
    assert [money(saturday[d])[:2] for d in ("2024-04-12", "2024-04-15")] == [
        (0, 50_000), (50_000, 0)]  # fmt: skip
    # 04-02, already past when it is known on 04-03's evening: paid at the start of 04-04.
    past = run([version(0), version(1, evening("2024-04-03"), pay_date=dt.date(2024, 4, 2))],
               "2024-04-04")  # fmt: skip
    assert [money(past[d])[:2] for d in ("2024-04-03", "2024-04-04")] == [
        (0, 50_000), (50_000, 0)]  # fmt: skip
    assert corrections(past) == {}
    # Only the status: `estimated` to `observed`, the date the same: paid on 04-05 as before.
    status = run([version(0, pay_date_status="estimated"),
                  version(1, evening("2024-04-02"), pay_date_status="observed")],
                 "2024-04-05")  # fmt: skip
    assert money(status["2024-04-05"])[:2] == (50_000, 0)
    assert not status["2024-04-04"].state.receivable_estimated.any()


def test_a_cancellation_undone_with_a_new_pay_date() -> None:
    # Paid 04-26 as first given; cancelled 04-12 (the receivable goes, -50,000 on 04-15);
    # `effective` again 04-18 with the pay date 05-03: +50,000 on 04-19, a receivable paid on
    # 05-03, not 04-26.
    first, later = dt.date(2024, 4, 26), dt.date(2024, 5, 3)
    rows = [version(0, pay_date=first),
            version(1, evening("2024-04-12"), status="cancelled", pay_date=first),
            version(2, evening("2024-04-18"), pay_date=later)]  # fmt: skip
    seen = run(rows, "2024-05-03")
    assert corrections(seen) == {"2024-04-15": -50_000, "2024-04-19": 50_000}
    assert [money(seen[d])[:2] for d in ("2024-04-26", "2024-05-02", "2024-05-03")] == [
        (0, 50_000), (0, 50_000), (50_000, 0)]  # fmt: skip


def test_an_estimated_pay_date_used_is_counted() -> None:
    # 6.6 E28: paid on 04-05 marked `estimated`: 1, owed on it before then too; made
    # `observed` before payment (known 04-03): 0; made `observed` after it (05-01): still 1.
    guess = version(0, pay_date_status="estimated")
    seen = run([guess], "2024-04-05")
    assert [estimated_used(seen[d].state) for d in ("2024-04-04", "2024-04-05")] == [1, 1]
    sure = version(1, evening("2024-04-03"), pay_date_status="observed")
    assert estimated_used(run([guess, sure], "2024-04-05")["2024-04-05"].state) == 0
    later = version(1, evening("2024-05-01"), pay_date_status="observed")
    assert estimated_used(run([guess, later], "2024-05-02")["2024-05-02"].state) == 1
    assert estimated_used(run([version(0)], "2024-04-05")["2024-04-05"].state) == 0


def test_a_new_pay_date_after_payment() -> None:
    # Row 9, Decision 1 (c): paid 04-05; a version known 05-01 gives 04-12, the same amount:
    # no entry, the cash as it was, and the change counted once.
    rows = [version(0), version(1, evening("2024-05-01"), pay_date=dt.date(2024, 4, 12))]
    seen = run(rows, "2024-05-03")
    assert corrections(seen) == {}
    assert [money(seen[d]) for d in ("2024-05-02", "2024-05-03")] == [(50_000, 0, ())] * 2
    assert int(seen["2024-05-03"].state.booked_paid_moved.sum()) == 1


def test_a_column_outside_the_cash_and_its_settlement() -> None:
    # Row 11, Decision 1 (d): `price_factor` 0.95 to 0.9474 and another `source`, known
    # 05-01: no entry and no stop.
    rows = [version(0, price_factor=0.95),
            version(1, evening("2024-05-01"), price_factor=0.9474, source="other")]  # fmt: skip
    seen = run(rows, "2024-05-03")
    assert (corrections(seen), money(seen["2024-05-03"])) == ({}, (50_000, 0, ()))


@pytest.mark.parametrize("booked", [True, False])
def test_a_dividend_whose_ex_date_moves_stops(booked: bool) -> None:
    # Row 12, Decision 1 (f): booked 04-01 on 100 shares, 40 sold on 04-02, a version known
    # 04-03 moves the ex-date to 04-08: E18 at the start of 04-04, nothing booked for 04-08.
    # Decision 6: the same where the amount is still to come (out on 04-10).
    out = {} if booked else {"ts_terms_available": evening("2024-04-10")}
    rows = [
        version(0, **out),
        version(
            1, evening("2024-04-03"), **out, ts_effective=dt.datetime(2024, 4, 8, tzinfo=dt.UTC)
        ),
    ]
    sold = {"2024-04-02": lambda s: dataclasses.replace(s, qty=np.array([60]),
                                                         sellable_qty=np.array([60]))}  # fmt: skip
    with pytest.raises(CapabilityError) as stopped:
        run(rows, "2024-04-08", after=sold)
    parts = stopped.value.parts
    assert parts["what"] == "a later version moves the ex-date of a cash dividend already entitled"
    assert parts["where"] == (
        "corporate_actions, on dividend D0 of X, read at the session of 2024-04-04"
    )
    assert parts["more"] == (
        "spec 5.3.3a (7) and (10), 5.6.11 and 6.6 E18; the spec gives no holding for an entitled"
        " dividend whose ex-date moves"
    )


def test_a_booked_dividend_of_another_kind_or_instrument() -> None:
    # A version known 04-03 that makes the booked dividend a special dividend stops, as
    # before this ticket. One that names another instrument is read on the first version's
    # (the resolver keeps a chain's instrument): the 50,000 paid on 04-05 as booked.
    special = [version(0), version(1, evening("2024-04-03"), kind="special_dividend")]
    with pytest.raises(NotImplementedError, match="a version that changes after it took effect"):
        run(special, "2024-04-04")
    other = [version(0), version(1, evening("2024-04-03"), instrument_id="Y")]
    seen = run(other, "2024-04-05")
    assert (corrections(seen), money(seen["2024-04-05"])[:2]) == ({}, (50_000, 0))


def test_cancelled_before_its_amount_is_out() -> None:
    # Decision 6: the amount to be published on 04-10, the dividend cancelled on 04-03:
    # the entitlement goes, with no row and no stop.
    out = evening("2024-04-10")
    rows = [
        version(0, ts_terms_available=out),
        version(1, evening("2024-04-03"), status="cancelled", ts_terms_available=out),
    ]
    seen = run(rows, "2024-04-12")
    assert seen["2024-04-01"].state.entitlement_qty.tolist() == [100]
    last = seen["2024-04-12"].state
    assert (last.entitlement_qty.tolist(), money(seen["2024-04-12"])) == ([], (0, 0, ()))
    assert corrections(seen) == {}
    # Revived: `effective` again on 04-08, so the data after the fact pays it: E18 where the
    # cancellation is read, at the start of 04-04 (decided by the owner, 2026-12-06).
    revived = [*rows, version(2, evening("2024-04-08"), ts_terms_available=out)]
    with pytest.raises(CapabilityError) as stopped:
        run(revived, "2024-04-12")
    parts = stopped.value.parts
    assert parts["what"] == (
        "a cash dividend cancelled before its amount is published, and paid in a later version"
    )
    assert parts["where"] == (
        "corporate_actions, on dividend D0 of X, read at the session of 2024-04-04"
    )
    assert parts["more"] == (
        "spec 5.3.3a (3) and (7), 5.6.11 and 6.6 E18; the spec does not say whether a later"
        " version gives back an entitlement that a cancellation took away"
    )
