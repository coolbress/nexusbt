"""Spec 5.6.3 (1)(a), 5.6.10, 5.3.3a (6): the session loop reads the resolver at a session's
start and applies the share events that take effect there (T3.9, #914). One instrument X in
won, sessions Monday 1 to Wednesday 3 of 2020-01-06; every expected number is by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import ActionsAt, DecimalRatioPolicy, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
NAN = float("nan")
OPEN = {n: dt.datetime(2020, 1, 5 + n, tzinfo=dt.UTC) for n in (1, 2, 3, 4)}  # 09:00 Seoul
OPEN[0] = dt.datetime(2020, 1, 3, tzinfo=dt.UTC)  # the Friday before the run


def event(eid: str, kind: str, day: int, num: int, den: int, **more: Any) -> dict[str, Any]:
    """A `corporate_actions` row effective at the open of session `day`, known well before."""
    known = dt.datetime(2019, 12, 20, 7, tzinfo=dt.UTC)
    return {"event_id": eid, "instrument_id": "X", "kind": kind, "ts_effective": OPEN[day],
            "ts_announced": known, "ts_terms_available": known, "ratio_num": num,
            "ratio_den": den, "status": "effective", "revision_of": None,
            "cash_per_share": None} | more  # fmt: skip


def table(rows: list[dict[str, Any]]) -> pa.Table:
    keys = dict.fromkeys(k for r in rows for k in r)  # every column, not the first row's alone
    return pa.Table.from_pylist([dict.fromkeys(keys) | r for r in rows])


def at(day: int, rows: list[dict[str, Any]]) -> ActionsAt:
    opened = OPEN.get(day, dt.datetime(2020, 1, 2, tzinfo=dt.UTC))  # -1: the Thursday
    return ActionsAt(opened, ResolvedActions(resolve(table(rows), opened).chains))


def step(state: AccountState, day: int, rows: list[dict[str, Any]], prev_mark: float, mark: float,
         monday: int | None = None, given: tuple[int, ...] = (0, 1)) -> AccountState:  # fmt: skip
    """Session `day`, halted, valued at `mark`; `monday` held at the starts of `given`."""
    bar = np.array([NAN])
    starts = () if monday is None else tuple((n, OPEN[n], np.array([monday])) for n in given)
    inputs = SessionInputs(day, bar, bar, np.array([mark]), np.ones(1, np.int64), 0,
                           actions=at(day, rows), before=at(day - 1, rows),
                           instruments=("X",), prev_mark=np.array([prev_mark]),
                           held_at_starts=starts)  # fmt: skip
    return step_session(state, None, inputs, SimConfig()).state


def held(qty: int) -> AccountState:
    shares = np.array([qty])
    return dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)


def test_two_share_events_on_one_date() -> None:
    # #914 Decisions, 9: 7 shares, a previous close of 1,200, a 3-for-2 split and a 1-for-2
    # consolidation on Monday: the product 3/4 once, 5 shares and a quarter of one at
    # 1,200 / (3/4), 400 won.
    rows = [event("S", "split", 1, 3, 2), event("C", "reverse_split", 1, 1, 2)]
    state = step(held(7), 1, rows, 1200.0, 1600.0)
    assert (int(state.qty[0]), state.cash_minor) == (5, 400)
    # The product, not one after the other: 3 shares, 1-for-2 and 2-for-1 stay 3, no cash
    # (one after the other would give 2 shares and a share's cash).
    rows = [event("C", "reverse_split", 1, 1, 2), event("S", "split", 1, 2, 1)]
    assert (int((after := step(held(3), 1, rows, 1200.0, 1200.0)).qty[0]), after.cash_minor) == (
        3, 0)  # fmt: skip


def test_fraction_at_the_last_valid_close() -> None:
    # #914 Decisions, 12: 7 shares, Monday's close 1,000, Tuesday halted, a 1-for-3 consolidation
    # on Wednesday: 2 shares and a third of a new share at 1,000 x 3, 1,000 won.
    rows = [event("C", "reverse_split", 3, 1, 3)]
    state = step(step(held(7), 2, rows, 1000.0, 1000.0), 3, rows, 1000.0, 3000.0)
    assert (int(state.qty[0]), state.cash_minor) == (2, 1_000)
    # Decisions, 15: a 2-for-1 split on Tuesday, halted, makes 14 shares and the stale mark
    # 1,000 x 0.5; Wednesday's fraction, two thirds of a new share, is paid at 500 x 3, 1,000
    # won: 4 x 1,500 + 1,000 = 7,000, what 7 shares at 1,000 were worth.
    rows = [event("S", "split", 2, 2, 1), *rows]
    tuesday = step(held(7), 2, rows, 1000.0, 500.0)
    assert (int(tuesday.qty[0]), tuesday.cash_minor) == (14, 0)
    state = step(tuesday, 3, rows, 500.0, 1500.0)
    assert (int(state.qty[0]), state.cash_minor) == (4, 1_000)
    assert 4 * 1500 + state.cash_minor == 7 * 1000


def test_terms_published_late() -> None:
    # 5.3.3a (6): a 2-for-1 split effective Monday whose terms come out at noon is applied at
    # the start of Tuesday, the first session after; Monday keeps the old quantity.
    noon = dt.datetime(2020, 1, 6, 3, tzinfo=dt.UTC)
    rows = [event("S", "split", 1, 2, 1, ts_announced=None, ts_terms_available=noon)]
    monday = step(held(100), 1, rows, 20_000.0, 10_000.0)
    assert int(monday.qty[0]) == 100
    tuesday = step(monday, 2, rows, 10_000.0, 10_000.0, monday=100)
    assert (int(tuesday.qty[0]), int(tuesday.sellable_qty[0])) == (200, 200)
    assert int(step(tuesday, 3, rows, 10_000.0, 10_000.0).qty[0]) == 200  # once only
    # #914 Decisions, 19: 50 bought on Monday at the split's prices stay 50: 100 x 2 + 50 = 250,
    # not 150 x 2 = 300. Without Monday's holding the loop does not guess.
    bought = held(150)
    tuesday = step(bought, 2, rows, 10_000.0, 10_000.0, monday=100)
    assert (int(tuesday.qty[0]), int(tuesday.sellable_qty[0])) == (250, 250)
    with pytest.raises(NotImplementedError, match="without the effective session's holding"):
        step(bought, 2, rows, 10_000.0, 10_000.0)
    with pytest.raises(NotImplementedError, match="without the effective session's holding"):
        step(bought, 2, rows, 10_000.0, 10_000.0, monday=150, given=(2,))  # not back to Monday
    # Monday's close is already in the new shares' terms: a fraction is not priced with it.
    rows = [event("C", "reverse_split", 1, 1, 3, ts_announced=None, ts_terms_available=noon)]
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        step(step(held(7), 1, rows, 1000.0, 3000.0), 2, rows, 3000.0, 3000.0, monday=7)


def walk(
    rows: list[dict[str, Any]],
    opening: int = 100,
    days: tuple[int, ...] = (0, 1, 2),
    traded: dict[int, int] | None = None,
    without: int | None = None,
    calendar: tuple[dt.date, ...] = (),
    past: dict[int, tuple[float, float]] | None = None,
) -> AccountState:
    """Sessions `days` one after another, from the starts since Thursday (session -1): `traded`
    shares are added after that session, and `without`'s start is left out of the starts."""
    state, bar = held(opening), np.array([NAN])
    starts = [(-1, at(-1, rows).ts_open, state.qty)]
    for day in days:
        now = at(day, rows)
        given = tuple(s for s in starts if s[0] != without)
        prices = tuple((n, np.array([mark]), np.array([close]))
                       for n, (mark, close) in (past or {}).items() if n < day)  # fmt: skip
        inputs = SessionInputs(day, bar, bar, np.array([1000.0]), np.ones(1, np.int64), 0,
                               actions=now, before=at(day - 1, rows), instruments=("X",),
                               prev_mark=np.array([1000.0]), held_at_starts=given,
                               calendar=calendar, past_prices=prices,
                               after_the_fact=ResolvedActions(resolve(table(rows), None).chains)
                               )  # fmt: skip
        starts.append((day, now.ts_open, state.qty))
        state = step_session(state, None, inputs, SimConfig()).state
        bought = (traded or {}).get(day, 0)
        state = dataclasses.replace(state, qty=state.qty + bought,
                                    sellable_qty=state.sellable_qty + bought)  # fmt: skip
    return state


def split(eid: str, day: int, num: int, den: int, late: int | None = None,
          **more: Any) -> dict[str, Any]:  # fmt: skip
    """A split effective at `day`'s open; `late`: its terms out at that day's noon in Seoul."""
    if late is not None:
        noon = OPEN[late] + dt.timedelta(hours=3)
        more = {"ts_announced": None, "ts_terms_available": noon} | more
    return event(eid, "split", day, num, den, **more)


def test_a_late_share_event_composes_with_the_others() -> None:
    # #969 Decisions, 1: 100 shares, a 2-for-1 split effective Friday (session 0) whose ratio
    # comes Monday noon, and a 2-for-1 on Monday on time: 100 x 2 x 2 = 400 on Tuesday, not 300.
    rows = [split("A", 0, 2, 1, late=1), split("B", 1, 2, 1)]
    after = walk(rows)
    assert (int(after.qty[0]), int(after.sellable_qty[0])) == (400, 400)
    # The same where both take effect Friday, and where the other one is late too and is applied
    # after the first: B on Monday, then A on Tuesday, or the other way round.
    assert int(walk([rows[0], split("B", 0, 2, 1)]).qty[0]) == 400
    assert int(walk([rows[0], split("B", 1, 2, 1, late=2)], days=(0, 1, 2, 3)).qty[0]) == 400
    assert int(walk([split("C", 0, 2, 1, late=0), split("A", 1, 2, 1, late=1)]).qty[0]) == 400
    # An event that took effect before the one applied late was in the holding then: 100 x 2
    # on Friday's start, a 2-for-1 effective Monday, late: 400, and what was traded stays.
    earlier = [split("P", 0, 2, 1), split("A", 1, 2, 1, late=1)]
    assert int(walk(earlier, traded={1: 50}).qty[0]) == 200 * 2 + 50
    # A trade since and another share event since: no fill's session is recorded, so it stops,
    # also for a trade the other event has already converted, and with nothing held then.
    for day, opening in ((0, 100), (1, 100), (1, 0)):
        with pytest.raises(NotImplementedError, match="and a trade since"):
            walk(rows, opening, traded={day: 50})
    with pytest.raises(NotImplementedError, match="without every session's holding since"):
        walk(rows, without=1)
    # Nothing held and nothing traded stays nothing.
    assert int(walk(rows, 0).qty[0]) == 0
    # A fraction the other event leaves is cash that was booked on another holding: 101
    # shares by 1-for-2 on Monday. The late event's own is paid (Decisions, 9).
    with pytest.raises(NotImplementedError, match="a fraction or cash"):
        walk([split("A", 0, 2, 1, late=1), split("B", 1, 1, 2)], 101)
    # A capital reduction's cash since was booked on the shares without the late event.
    cut = event("B", "capital_reduction", 1, 1, 1, cash_per_share=10.0,
                pay_date=dt.date(2020, 1, 9))  # fmt: skip
    with pytest.raises(NotImplementedError, match="a fraction or cash"):
        walk([rows[0], cut], calendar=tuple(OPEN[n].date() for n in sorted(OPEN)))


def test_another_event_that_took_effect_first_and_a_dividend() -> None:
    # B takes effect Friday, applied late on Tuesday; A takes effect Monday, applied later
    # still. 50 bought Friday are in B's new shares but in the holding A found: it stops, also
    # where a later buy of 50 hides it from the starts since A's effective session.
    rows = [split("B", 0, 2, 1, late=1), split("A", 1, 2, 1, late=2)]
    with pytest.raises(NotImplementedError, match="and a trade since"):
        walk(rows, days=(0, 1, 2, 3), traded={0: 50, 2: 50})


CALENDAR = tuple(OPEN[n].date() for n in sorted(OPEN))
ANNOUNCED = dt.datetime(2019, 12, 20, 7, tzinfo=dt.UTC)


def paying(day: int = 2) -> dict[str, Any]:
    """500 won a share, ex at `day`'s open, the amount out Tuesday noon, paid at session 4."""
    noon = OPEN[3] + dt.timedelta(hours=3)
    return event("D", "cash_dividend", day, 1, 1, ratio_num=None, ratio_den=None,
                 cash_per_share=500.0, pay_date=CALENDAR[4], ts_terms_available=noon)  # fmt: skip


def entitled(state: AccountState) -> tuple[int, list[int], list[int]]:
    amounts = state.entitlement_amount_minor.tolist()
    return int(state.qty[0]), state.entitlement_qty.tolist(), amounts


@pytest.mark.parametrize("other", [split("P", 0, 2, 1, late=0), split("B", 1, 2, 1)])
def test_a_dividend_counting_another_events_shares_is_computed(other: dict[str, Any]) -> None:
    # #969 Decisions, 5: 100 shares, 500 won a share ex Tuesday (session 2), A's ratio late.
    # The other 2-for-1 is in the 200 held at the ex-date: P, effective Friday and applied
    # Monday, before A (effective Monday); or B, effective Monday, after A (effective Friday).
    late = split("A", 1 if other["event_id"] == "P" else 0, 2, 1, late=2)
    waiting = [other, late | {"ts_announced": ANNOUNCED}, paying()]
    # While A waits, the amount after the fact, for the report alone, is 400 x 500.
    at_ex = walk(waiting, calendar=CALENDAR)
    assert entitled(at_ex) == (200, [200], [200_000])
    # A applied: 200 x 2 = 400 shares entitled and held, announced before or not.
    for rows in (waiting, [other, late, paying()]):
        applied = walk(rows, days=(0, 1, 2, 3), calendar=CALENDAR)
        assert entitled(applied) == (400, [400], [200_000])
        assert walk(rows, days=(0, 1, 2, 3, 4), calendar=CALENDAR).cash_minor == 200_000


@pytest.mark.parametrize(
    ("rows", "shares", "won"),
    [
        # A 1-for-2 effective Friday, late; B 2-for-1 on Monday: 101, 50, 100.
        ([split("A", 0, 1, 2, late=2), split("B", 1, 2, 1)], 202, 50_000),
        # P 2-for-1 Friday before A, 1-for-2 effective Monday, late: 101, 202, 101.
        ([split("P", 0, 2, 1, late=0), split("A", 1, 1, 2, late=2)], 202, 50_500),
        # The other one's fraction on the account: A 2-for-1 Friday, late, B 1-for-2 on
        # Monday: 50 held, and 101, 202, 101.
        ([split("A", 0, 2, 1, late=2), split("B", 1, 1, 2)], 50, 50_500),
    ],
)
def test_the_report_amount_with_a_fraction_is_in_effective_order(
    rows: list[dict[str, Any]], shares: int, won: int
) -> None:
    # #969 Decisions, 8: while A's ratio is awaited, the amount after the fact counts whole
    # shares event by event as they took effect; 101 shares, 500 won ex Tuesday.
    announced = [r | {"ts_announced": ANNOUNCED} if r["event_id"] == "A" else r for r in rows]
    state = walk([*announced, paying()], 101, calendar=CALENDAR)
    assert entitled(state) == (shares, [shares], [won])


def test_the_report_amount_after_a_trade_is_as_before() -> None:
    # #969 Decisions, 8: 50 bought Monday, after P and A took effect: 101 by A alone is 50,
    # and the other 151 of the 252 stay, 201 x 500.
    rows = [split("P", 0, 2, 1, late=0), split("A", 1, 1, 2, late=2, ts_announced=ANNOUNCED)]
    state = walk([*rows, paying()], 101, traded={1: 50}, calendar=CALENDAR)
    assert entitled(state) == (252, [252], [100_500])


def test_a_dividend_counting_another_events_shares_stops() -> None:
    # A trade since still stops (#969 Decisions, 5): once A is applied after P; at the
    # ex-date where B took effect after A, as before.
    after_p = [split("P", 0, 2, 1, late=0), split("A", 1, 2, 1, late=2), paying()]
    with pytest.raises(NotImplementedError, match="and a trade since"):
        walk(after_p, days=(0, 1, 2, 3), traded={1: 50}, calendar=CALENDAR)
    waits = split("A", 0, 2, 1, late=2) | {"ts_announced": ANNOUNCED}
    with pytest.raises(NotImplementedError, match="after two share events"):
        walk([waits, split("B", 1, 2, 1), paying()], traded={1: 50}, calendar=CALENDAR)
    # A fraction: 101 shares, 1-for-2. The ex-date does not stop for it, as the ratio is not
    # out; once it is, the run stops.
    half = [after_p[0], split("A", 1, 1, 2, late=2, ts_announced=ANNOUNCED), paying()]
    with pytest.raises(NotImplementedError, match="a fraction or cash"):
        walk(half, 101, days=(0, 1, 2, 3), calendar=CALENDAR)
    # With no other share event, a session missing from the starts after the split's day is
    # not read: 100 entitled, and 200 x 500 for the report.
    alone = walk([waits, paying()], without=1, calendar=CALENDAR)
    assert entitled(alone) == (100, [100], [100_000])
    # One applied from the ex-date's start on is not in the dividend's shares: A effective
    # Friday, the dividend ex Monday, B on Tuesday: 200 entitled, 400 held.
    rows = [split("A", 0, 2, 1, late=2), split("B", 2, 2, 1), paying(1)]
    assert entitled(walk(rows, days=(0, 1, 2, 3), calendar=CALENDAR))[:2] == (400, [200])


def test_a_late_and_an_on_time_event_at_one_start_compose() -> None:
    # #969 Decisions, 6: 100 shares, A 2-for-1 effective Friday, its ratio out Friday noon,
    # and B 2-for-1 effective Monday, on time: both applied at Monday's start, 400.
    rows = [split("A", 0, 2, 1, late=0), split("B", 1, 2, 1)]
    after = walk(rows, days=(0, 1))
    assert (int(after.qty[0]), int(after.sellable_qty[0])) == (400, 400)
    # Decisions, 11: 50 bought Friday are before B, which takes effect at Monday's start:
    # (100 x 2 + 50) x 2 = 500.
    after = walk(rows, days=(0, 1), traded={0: 50})
    assert (int(after.qty[0]), int(after.sellable_qty[0])) == (500, 500)
    # Not so with an event applied at an earlier start: no fill's session is recorded.
    since = [split("A", 0, 2, 1, late=1), rows[1]]
    with pytest.raises(NotImplementedError, match="and a trade since"):
        walk(since, traded={0: 50})
    # The late one first: a bonus issue of Monday locks its new shares on the 200.
    pay = CALENDAR[4]
    bonus = [rows[0], event("B", "bonus_issue", 1, 3, 2, pay_date=pay)]
    after = walk(bonus, days=(0, 1), calendar=CALENDAR)
    assert (int(after.qty[0]), int(after.sellable_qty[0])) == (300, 200)
    # A dividend ex Monday is per share before Monday's own events (5.6.11): on the 200.
    after = walk([*rows, paying(1)], days=(0, 1), calendar=CALENDAR)
    assert (int(after.qty[0]), after.entitlement_qty.tolist()) == (400, [200])
    # Decisions, 12: a fraction the on-time one leaves is paid at Friday's traded close,
    # 1,500: 200 to 66 shares, and 2/3 x 1,500 x 3 = 3,000. Without one it stops, whatever
    # Friday's valuation price.
    third = [rows[0], split("B", 1, 1, 3)]
    after = walk(third, days=(0, 1), past={0: (1500.0, 1500.0)})
    assert (int(after.qty[0]), after.cash_minor) == (66, 3_000)
    for past in (None, {0: (1500.0, NAN)}):
        with pytest.raises(NotImplementedError, match="without a previous raw close"):
            walk(third, days=(0, 1), past=past)
    # Two dates at one start are read one by one. A 1-for-2, applied Monday with B 2-for-1,
    # and C 1-for-4, also of Friday, its ratio out Monday noon: Friday's 100 by 1/8 leave a
    # fraction, which the product of A and B would hide.
    three = [split("C", 0, 1, 4, late=1), split("A", 0, 1, 2, late=0), split("B", 1, 2, 1)]
    with pytest.raises(NotImplementedError, match="a fraction or cash"):
        walk(three)


def test_a_late_share_event_that_would_leave_less_than_nothing_stops() -> None:
    # #969 Decisions, 10: 100 shares, a 1-for-2 from Friday, its ratio late, 80 sold before
    # it is out: 50 - 80 is no holding. 50 sold leave 0.
    rows = [split("A", 0, 1, 2, late=0)]
    with pytest.raises(NotImplementedError, match="late share event on a holding traded since"):
        walk(rows, days=(0, 1), traded={0: -80})
    assert int(walk(rows, days=(0, 1), traded={0: -50}).qty[0]) == 0
    # Below 0 at a start between, and bought back since: the 80 could still not be sold. 50
    # sold and 400 bought are 400.
    later = [split("A", 0, 1, 2, late=1)]
    with pytest.raises(NotImplementedError, match="late share event on a holding traded since"):
        walk(later, traded={0: -80, 1: 400})
    assert int(walk(later, traded={0: -50, 1: 400}).qty[0]) == 400
    # More sold than could be sold: a 2-for-1 bonus issue of Friday has 100 of 200 locked,
    # so the 1-for-2 leaves 50 sellable, and 80 were sold; with an on-time one beside it too.
    bonus = event("N", "bonus_issue", 0, 2, 1, pay_date=CALENDAR[4])
    for beside in ([], [split("B", 2, 2, 1)]):
        locked = [bonus, split("A", 1, 1, 2, late=1), *beside]
        with pytest.raises(NotImplementedError, match="holding traded since"):
            walk(locked, traded={1: -80}, calendar=CALENDAR)
    # The same with a dividend gone ex in between, whose entitlement waits for the ratio.
    waits = split("A", 0, 1, 2, late=2, ts_announced=ANNOUNCED)
    with pytest.raises(NotImplementedError, match="short holding"):
        walk([waits, paying(1)], days=(0, 1, 2, 3), traded={0: -80}, calendar=CALENDAR)


@pytest.mark.parametrize("announced", [True, False])
def test_a_dividend_counts_an_event_applied_late_on_its_ex_date(announced: bool) -> None:
    # #969 Decisions, 3 and 5: P 2-for-1 effective Friday, its ratio out Monday noon, so
    # applied at Tuesday's start, the ex-date; A 2-for-1 effective Monday, late. The 200
    # then held are entitled, and A makes them 400: 200,000, in the report while A waits.
    early = {"ts_announced": ANNOUNCED}
    late = split("A", 1, 2, 1, late=2, **(early if announced else {}))
    rows = [split("P", 0, 2, 1, late=1, **early), late, paying()]
    at_ex = walk(rows, calendar=CALENDAR)
    assert entitled(at_ex) == (200, [200], [200_000 if announced else 100_000])
    applied = walk(rows, days=(0, 1, 2, 3), calendar=CALENDAR)
    assert entitled(applied) == (400, [400], [200_000])
    assert walk(rows, days=(0, 1, 2, 3, 4), calendar=CALENDAR).cash_minor == 200_000
    # A trade since A took effect still stops: at the ex-date where A is known to wait,
    # else once A is applied.
    stop = "after two share events" if announced else "and a trade since"
    with pytest.raises(NotImplementedError, match=stop):
        walk(rows, days=(0, 1, 2, 3), traded={1: 50}, calendar=CALENDAR)


#: (valuation price, traded close) of the sessions from Thursday: 1,000 that day, then more.
PRICES = {-1: (1000.0, 1000.0), 0: (2000.0, 2000.0), 1: (2100.0, 2100.0), 2: (2200.0, 2200.0)}
NONE = (NAN, NAN)


def paid(state: AccountState) -> tuple[int, int]:
    return int(state.qty[0]), state.cash_minor


def test_a_late_events_fraction_is_paid_at_the_close_before_it() -> None:
    # #969 Decisions, 2: 105 shares, a 1-for-2 effective Friday whose ratio comes Monday
    # noon, Thursday's close 1,000: half a new share at 1,000 / 0.5, 1,000 won. A halt on
    # Thursday leaves its valuation price. What was sold since stays sold.
    rows = [split("A", 0, 1, 2, late=1)]
    assert paid(walk(rows, 105, past=PRICES)) == (52, 1_000)
    assert paid(walk(rows, 105, past=PRICES | {-1: (1000.0, NAN)})) == (52, 1_000)
    assert paid(walk(rows, 105, traded={0: -10}, past=PRICES)) == (42, 1_000)
    # No close before the event in the data: the first one after it, Monday's 2,100 here,
    # not divided again: half a share, 1,050.
    after = {-1: NONE, 0: NONE, 1: (2100.0, 2100.0)}
    assert paid(walk(rows, 105, past=after)) == (52, 1_050)
    # No close after it yet, or a session's prices not given, up to the one used: it stops.
    for past in ({-1: NONE, 0: NONE, 1: NONE}, {0: PRICES[0]}, {-1: NONE, 1: PRICES[1]}):
        with pytest.raises(NotImplementedError, match="without a previous raw close"):
            walk(rows, 105, past=past)
    # A first close after another share event took effect is in that one's terms too: with a
    # 2-for-1 on Monday, Monday's close is not a price of the 1-for-2's new share.
    both = [*rows, split("B", 1, 2, 1)]
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        walk(both, 105, past=after)
    # A halt on Thursday and an earlier split still waiting: its valuation price cannot
    # hold that split's factor, so it is not read.
    thursday = {"ts_effective": dt.datetime(2020, 1, 2, tzinfo=dt.UTC),
                "ts_terms_available": OPEN[4], "ts_announced": ANNOUNCED}  # fmt: skip
    waits = [event("W", "split", 1, 3, 1, **thursday), *rows]
    assert paid(walk(waits, 105, past=PRICES)) == (52, 1_000)
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        walk(waits, 105, past=PRICES | {-1: (1000.0, NAN)})
    # A dividend gone ex since waits for the ratio: 52 shares, 26,000 (#915 Decisions, 13).
    rows = [split("A", 0, 1, 2, late=2, ts_announced=ANNOUNCED), paying(1)]
    state = walk(rows, 105, days=(0, 1, 2, 3), calendar=CALENDAR, past=PRICES)
    assert (*paid(state), state.entitlement_amount_minor.tolist()) == (52, 1_000, [26_000])


def test_a_late_consolidation_alone_leaving_a_fraction_composes() -> None:
    # #969 Decisions, 9: 105 shares, a 1-for-2 effective Friday, late, a 2-for-1 on Monday
    # already applied: 52 shares and 1,000 won, then 104 through the other one.
    rows = [split("A", 0, 1, 2, late=1), split("B", 1, 2, 1)]
    after = walk(rows, 105, past=PRICES)
    assert (*paid(after), int(after.sellable_qty[0])) == (104, 1_000, 104)
    # 1 share: nothing is left through either, and its half is paid.
    after = walk(rows, 1, past=PRICES)
    assert (*paid(after), int(after.opened_session[0])) == (0, 1_000, -1)
    # As they took effect, not as applied: B 3-for-1 of Tuesday is applied before C, a
    # 1-for-3 of Monday, late. 105 by A is 52, by C 17 and a third: C leaves a fraction too.
    out_of_order = [split("A", 0, 1, 2, late=3), split("C", 1, 1, 3, late=2),
                    split("B", 2, 3, 1)]  # fmt: skip
    with pytest.raises(NotImplementedError, match="a fraction or cash"):
        walk(out_of_order, 105, days=(0, 1, 2, 3, 4), calendar=CALENDAR, past=PRICES)
    # A fraction of the other one too (on the 52, though not on the account's 105 x 3), a
    # late split that is no consolidation, locked new shares, and a dividend between stop.
    bonus = event("B", "bonus_issue", 1, 2, 1, pay_date=CALENDAR[4])
    for other, opening in (
        ([rows[0], split("B", 1, 1, 3)], 105),
        ([split("A", 0, 3, 2, late=1), rows[1]], 105),
        ([rows[0], bonus], 105),
        ([split("A", 0, 1, 2, late=2, ts_announced=ANNOUNCED), rows[1], paying(1)], 105),
    ):
        with pytest.raises(NotImplementedError, match=r"a fraction or cash|two share events"):
            walk(other, opening, days=(0, 1, 2, 3), calendar=CALENDAR, past=PRICES)


def test_pending_order_rebased_at_the_session_start() -> None:
    # A buy of 10 decided on Monday, due Tuesday, across a 1-for-3 consolidation on Tuesday:
    # 3 / 0 / 0 / 3 and still NEW at the rebase, then accepted (#914 Decisions, 5 and 6).
    rows = [event("C", "reverse_split", 2, 1, 3)]
    state = o.add(held(0), instrument_idx=0, side=Side.BUY, requested_qty=10,
                  decision_price=1000.0, eligible_from_session=2)  # fmt: skip
    bar = np.array([NAN])
    inputs = SessionInputs(2, bar, bar, np.array([3000.0]), np.ones(1, np.int64), 0,
                           actions=at(2, rows), before=at(1, rows), instruments=("X",),
                           prev_mark=np.array([1000.0]))  # fmt: skip
    result = step_session(state, None, inputs, SimConfig())
    kinds = [(e.kind, e.reason, e.status.name) for _, e in result.events][:2]
    assert kinds == [("order_rebased", None, "NEW"), ("ACCEPTED", None, "ACCEPTED")]
    assert int(result.state.order_requested_qty[0]) == 3


def test_new_shares_and_cash_by_the_pay_date() -> None:
    # A bonus issue 3/2 on Monday paid Wednesday (session 3): 150 held, 100 sellable until
    # Wednesday's start (#914 Decisions, 1). A sell of 150 before then stops: `not_sellable`.
    calendar = tuple(OPEN[n].date() for n in sorted(OPEN))
    wed = calendar[3]

    def run(state: AccountState, day: int, rows: list[dict[str, Any]]) -> AccountState:
        bar = np.array([1000.0])
        inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(day, rows),
                               before=at(day - 1, rows), instruments=("X",), prev_mark=bar,
                               calendar=calendar, currency="KRW")  # fmt: skip
        return step_session(state, None, inputs, SimConfig()).state

    bonus = [event("B", "bonus_issue", 1, 3, 2, pay_date=wed)]
    states = [run(held(100), 1, bonus)]
    states += [run(states[-1], day, bonus) for day in (2, 3)]
    assert [(int(s.qty[0]), int(s.sellable_qty[0])) for s in states] == [(150, 100)] * 2 + [
        (150, 150)
    ]
    # Decisions, 17: a 2-for-1 split and a 0.10 stock dividend on one date: 220, 20 locked.
    both = [event("S", "split", 1, 2, 1), event("D", "stock_dividend", 1, 11, 10, pay_date=wed)]
    after = run(held(100), 1, both)
    assert (int(after.qty[0]), int(after.sellable_qty[0])) == (220, 200)
    assert int(run(run(after, 2, both), 3, both).sellable_qty[0]) == 220  # sellable Wednesday
    today = [both[0], event("D", "stock_dividend", 1, 11, 10, pay_date=calendar[1])]
    assert int(run(held(100), 1, today).sellable_qty[0]) == 220  # paid at once: none locked
    sell = o.add(states[0], instrument_idx=0, side=Side.SELL, requested_qty=150,
                 decision_price=1000.0, eligible_from_session=2)  # fmt: skip
    # #914 Decisions, 21: 100 fill, and 50 carry over as one `blocked(not_sellable)` event.
    bar = np.array([1000.0])
    inputs = SessionInputs(2, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(2, bonus),
                           before=at(1, bonus), instruments=("X",), prev_mark=bar,
                           calendar=calendar)  # fmt: skip
    result = step_session(sell, None, inputs, SimConfig())
    told = [(e.kind, e.reason, e.qty, e.status.name) for p, e in result.events if p.name == "OPEN"]
    assert told == [("fill", None, 100, "PARTIALLY_FILLED"),
                    ("blocked", "not_sellable", 50, "PARTIALLY_FILLED")]  # fmt: skip
    assert (int(result.state.qty[0]), int(result.state.order_remaining_qty[0])) == (50, 50)
    assert (result.state.cash_minor, int(result.state.sellable_qty[0])) == (100_000, 0)
    # A paid capital reduction amended after it took effect (5.3.3a (7)), a pay date that is
    # no session, and an estimated one stop; nothing is booked for them.
    cut = event("C", "capital_reduction", 1, 4, 5, cash_per_share=1000.0, pay_date=wed)
    more = cut | {"event_id": "C2", "revision_of": "C", "cash_per_share": 1500.0,
                  "ts_announced": OPEN[2], "ts_terms_available": OPEN[2]}  # fmt: skip
    with pytest.raises(NotImplementedError, match=r"5\.3\.3a \(7\)"):
        run(run(held(100), 1, [cut, more]), 2, [cut, more])
    # #914 Decisions, 20: cash in another currency than the market's stops, and so does a
    # later version that changes only the currency; the market's own is booked.
    with pytest.raises(NotImplementedError, match="cash in USD, not KRW"):
        run(held(100), 1, [cut | {"currency": "USD"}])
    assert run(held(100), 1, [cut | {"currency": "KRW"}]).receivable_amount_minor.tolist() == [
        100_000]  # fmt: skip
    relabel = more | {"cash_per_share": 1000.0, "currency": "USD"}
    with pytest.raises(NotImplementedError, match=r"5\.3\.3a \(7\)"):
        run(run(held(100), 1, [cut, relabel]), 2, [cut, relabel])
    for odd in ({"pay_date": dt.date(2020, 1, 11)}, {"pay_date_status": "estimated"}):
        with pytest.raises(NotImplementedError, match="pay date"):
            run(held(100), 1, [cut | odd])
        # Where the pay date is not read, it does not stop: a split, a name not held.
        split = event("S", "split", 1, 2, 1, pay_date=wed) | odd
        assert int(run(held(100), 1, [split]).qty[0]) == 200
        assert int(run(held(0), 1, [event("D", "stock_dividend", 1, 11, 10) | odd]).qty[0]) == 0


def test_literal_decimal_in_the_loop() -> None:
    # #914 Decisions, 10 in the loop: without an exact ratio, `literal` reads the row's own
    # `share_factor`, else 1 + `ratio_new_per_old` exactly (0.14: 57/50, 100 shares to 114);
    # the default stops for T3.9b's exclusion.
    rows = [event("S", "reverse_split", 1, 1, 1, ratio_num=None, ratio_den=None, share_factor=0.5),
            event("D", "stock_dividend", 1, 1, 1, ratio_num=None, ratio_den=None,
                  ratio_new_per_old=0.14, instrument_id="Y")]  # fmt: skip
    bar, two = np.array([NAN, NAN]), np.ones(2, np.int64)
    inputs = SessionInputs(1, bar, bar, np.array([1.0, 1.0]), two, 0, actions=at(1, rows),
                           before=at(0, rows), instruments=("X", "Y"))  # fmt: skip
    state = dataclasses.replace(AccountState.start(2, 0), qty=np.array([100, 100]),
                                sellable_qty=np.array([100, 100]))  # fmt: skip
    literal = SimConfig(decimal_ratio=DecimalRatioPolicy.LITERAL)
    assert step_session(state, None, inputs, literal).state.qty.tolist() == [50, 114]
    with pytest.raises(NotImplementedError, match=r"T3\.9b"):
        step_session(state, None, inputs, SimConfig())


def test_what_the_loop_does_not_apply_stops() -> None:
    # A version changed after it took effect (5.3.3a (7)); a held name's cash dividend.
    first = event("S", "split", 1, 2, 1)
    later = dt.datetime(2020, 1, 6, 3, tzinfo=dt.UTC)  # Monday, after the open
    amended = event("S2", "split", 1, 3, 1, revision_of="S", ts_announced=later,
                    ts_terms_available=later)  # fmt: skip
    monday = step(held(100), 1, [first], 10_000.0, 5_000.0)
    with pytest.raises(NotImplementedError, match=r"5\.3\.3a \(7\)"):
        step(monday, 2, [first, amended], 5_000.0, 5_000.0)
    # Its terms pending on Tuesday, or a cancellation: it stops, and is never applied twice.
    tuesday = dt.datetime(2020, 1, 7, 3, tzinfo=dt.UTC)
    pending = amended | {"ts_terms_available": tuesday}
    cancelled = amended | {"status": "cancelled"}
    for second in (pending, cancelled):
        with pytest.raises(NotImplementedError, match=r"5\.3\.3a \(7\)"):
            step(monday, 2, [first, second], 5_000.0, 5_000.0)
    # A new version that leaves the ratio the loop applied is not applied again, and stops not.
    same = amended | {"ratio_num": 2, "pay_date": dt.date(2020, 1, 9)}
    assert int(step(monday, 2, [first, same], 5_000.0, 5_000.0).qty[0]) == 200
    # The history before the run is not applied at its first session.
    assert int(step(held(100), 3, [first], 5_000.0, 5_000.0).qty[0]) == 100
    with pytest.raises(AssertionError, match="not in the market block"):
        step(held(100), 1, [first | {"instrument_id": "Y"}], 10_000.0, 5_000.0)
    dividend = event("D", "cash_dividend", 2, 1, 1, ratio_num=None, ratio_den=None,
                     cash_per_share=100.0)  # fmt: skip
    with pytest.raises(NotImplementedError, match=r"a cash dividend's pay date None"):
        step(held(100), 2, [dividend], 10_000.0, 10_000.0)
    assert int(step(held(0), 2, [dividend], 10_000.0, 10_000.0).qty[0]) == 0
    # A capital reduction with no ratio at all, and a stock dividend below 1, are not read.
    bare = event("R", "capital_reduction", 2, 1, 1, ratio_num=None, ratio_den=None)
    with pytest.raises(NotImplementedError, match="without a ratio in the loop"):
        step(held(100), 2, [bare], 10_000.0, 10_000.0)
    with pytest.raises(NotImplementedError, match="gives no new shares"):
        step(held(100), 2, [event("D", "stock_dividend", 2, 9, 10)], 10_000.0, 10_000.0)
