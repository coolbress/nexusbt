"""Spec 5.6.11: a cash dividend in the session loop (#915), X in won; numbers by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState, Event
from nexusbt.accounting._journal import KINDS
from nexusbt.contracts import ActionsAt, CapabilityError, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
DAYS = tuple(dt.date.fromisoformat(f"2024-{d}") for d in
             ("03-28", "03-29", "04-01", "04-02", "04-03"))  # fmt: skip
OPEN = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)  # 09:00 Seoul
KNOWN = dt.datetime(2024, 3, 1, tzinfo=dt.UTC)
MONDAY = 2


def event(eid: str, kind: str = "cash_dividend", day: int = MONDAY, **more: Any) -> dict[str, Any]:
    """A `corporate_actions` row effective at the open of session `day`, known well before."""
    return {"event_id": eid, "instrument_id": "X", "kind": kind, "ts_effective": OPEN[day],
            "ts_announced": KNOWN, "ts_terms_available": KNOWN, "status": "effective",
            "revision_of": None, "cash_per_share": None, "ratio_num": None, "ratio_den": None,
            "pay_date": None, "pay_date_status": None, "currency": None,
            "gross_or_net": None} | more  # fmt: skip


def dividend(cash: float | None = 500.0, pay: int = 4, **more: Any) -> dict[str, Any]:
    return event("D", cash_per_share=cash, pay_date=DAYS[pay], **more)


def at(day: int, rows: list[dict[str, Any]]) -> ActionsAt:
    table = pa.Table.from_pylist(rows)
    return ActionsAt(OPEN[day], ResolvedActions(resolve(table, OPEN[day]).chains))


def step(state: AccountState, day: int, rows: list[dict[str, Any]],
         held_at: dict[int, int] | None = None,
         calendar: tuple[dt.date, ...] = DAYS,
         config: SimConfig | None = None) -> StepResult:  # fmt: skip
    """Session `day` at 10,000 won; `held_at`: the holding at the start of earlier sessions."""
    bar = np.array([10_000.0])
    starts = tuple((n, OPEN[n], np.array([q])) for n, q in (held_at or {}).items())
    inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(day, rows),
                           before=at(day - 1, rows), instruments=("X",), prev_mark=bar,
                           calendar=calendar, currency="KRW", held_at_starts=starts,
                           after_the_fact=ResolvedActions(resolve(
                               pa.Table.from_pylist(rows), None).chains))  # fmt: skip
    return step_session(state, inputs, config or SimConfig())


def holding(qty: int) -> AccountState:
    shares = np.array([qty])
    return dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)


def booked(state: AccountState) -> tuple[int, list[int]]:
    return state.cash_minor, state.receivable_amount_minor.tolist()


def test_entitlement_from_previous_close_holding() -> None:
    # 10 shares held at Friday's close and 10 bought at Monday's open: the dividend of 500 won
    # is the 10 shares', 5,000 won, paid on Wednesday; the 10 bought earn nothing (G-111).
    state = o.add(holding(10), instrument_idx=0, side=Side.BUY, requested_qty=10,
                  decision_price=10_000.0, eligible_from_session=MONDAY)  # fmt: skip
    state = dataclasses.replace(state, cash_minor=100_000)
    state = step(state, MONDAY, [dividend()]).state
    assert (int(state.qty[0]), *booked(state)) == (20, 0, [5_000])
    state = step(step(state, 3, [dividend()]).state, 4, [dividend()]).state
    assert booked(state) == (5_000, [])
    # A 2-for-1 split on the same date: 200 shares, and 100 x 500 = 50,000 on the 100 of the
    # evening before, not 100,000.
    split = event("S", "split", ratio_num=2, ratio_den=1)
    after = step(holding(100), MONDAY, [split, dividend()]).state
    assert (int(after.qty[0]), *booked(after)) == (200, 0, [50_000])
    # Terms published at the ex-date's own start are a receivable at once (5.6.11 Amount).
    on_time = dividend(ts_terms_available=OPEN[MONDAY])
    assert booked(step(holding(100), MONDAY, [on_time]).state) == (0, [50_000])
    assert booked(step(holding(100), MONDAY, [dividend(0.0)]).state) == (0, [0])  # not an error
    # Nothing held at the previous close: nothing is booked.
    assert booked(step(holding(0), MONDAY, [dividend()]).state) == (0, [])


def kept(state: AccountState) -> list[tuple[object, ...]]:
    """The `booked_` cells, a row a chain."""
    return list(zip(state.booked_event_chain_id.to_pylist(), state.booked_instrument_idx.tolist(),
                    state.booked_qty.tolist(), state.booked_amount_minor.tolist(),
                    state.booked_paid.tolist(), state.booked_ts_effective.tolist(),
                    state.booked_pay_date.tolist(), state.booked_pay_status.tolist(),
                    strict=True))  # fmt: skip


def test_a_booked_dividend_is_kept_after_it_is_paid() -> None:
    # 100 shares, 500 won, 15% withheld: chain D on the 100 shares of Friday's close, 42,500
    # its money, ex Monday 04-01 (UTC microseconds) and paid Wednesday 04-03 (19,816 days
    # since 1970), status `estimated` (code 2); marked paid at Wednesday's start, and kept.
    row = dividend(pay_date_status="estimated")
    taxed = SimConfig(withholding=0.15)
    state = step(holding(100), MONDAY, [row], config=taxed).state
    monday = (OPEN[MONDAY] - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(microseconds=1)
    assert kept(state) == [("D", 0, 100, 42_500, 0, monday, 19_816, 2)]
    state = step(step(state, 3, [row], config=taxed).state, 4, [row], config=taxed).state
    assert (state.cash_minor, kept(state)) == (
        42_500,
        [("D", 0, 100, 42_500, 1, monday, 19_816, 2)],
    )
    # From an entitlement, on its fixed quantity once the amount is out.
    late = [dividend(ts_terms_available=OPEN[3])]
    state = step(step(holding(100), MONDAY, late).state, 3, late).state
    assert [r[:5] for r in kept(state)] == [("D", 0, 100, 50_000, 0)]
    # Nothing held: nothing kept.
    assert kept(step(holding(0), MONDAY, [row]).state) == []


def test_pay_dates_other_than_a_later_session() -> None:
    # G-111's numbers: ex Monday 04-01, pay date 03-28. Nothing on 03-28; on 04-01 the 10
    # shares' 5,000 won are a receivable and cash in one session (`pay_before_ex` and its E30
    # are not written yet).
    rows = [dividend(pay=0)]
    assert booked(step(holding(10), 1, rows).state) == (0, [])
    result = step(holding(10), MONDAY, rows)
    assert booked(result.state) == (5_000, [])
    assert result.value_minor == 10 * 10_000 + 5_000
    # 5.6.11 Payment: an estimated date is used as it is, and the receivable says so.
    for status in ("estimated", "observed"):
        state = step(holding(10), MONDAY, [dividend(pay_date_status=status)]).state
        assert state.receivable_estimated.tolist() == [status == "estimated"]
    # A pay date past the calendar's last session is not paid in it.
    beyond = [dividend(pay=4)]
    state = step(holding(10), MONDAY, beyond, calendar=DAYS[:4]).state
    assert booked(step(state, 3, beyond, calendar=DAYS[:4]).state) == (0, [5_000])


def test_a_withholding_in_whole_won_is_booked() -> None:
    # #1083 Decision 2: 15% of 100 x 500 is 7,500, its own `dividend_tax` row of the chain
    # after the entitlement's 50,000, and the receivable 42,500; a `net` row has none.
    taxed = SimConfig(withholding=0.15)
    result = step(holding(100), MONDAY, [dividend()], config=taxed)
    state = result.state
    rows = [
        (KINDS[k], a)
        for k, a in zip(
            state.journal_kind.tolist(), state.journal_amount_minor.tolist(), strict=True
        )
    ]
    assert (booked(state), rows) == ((0, [42_500]), [
        ("dividend_entitlement", 50_000), ("dividend_tax", -7_500),
        ("receivable_booked", 42_500)])  # fmt: skip
    assert state.journal_event_chain_id.to_pylist() == ["D"] * 3
    assert result.entries == (Event("distributions", 50_000), Event("taxes", -7_500))
    none = SimConfig(withholding={"KR": 0.0, "US": 0.0})
    for row, config in ((dividend(gross_or_net="net"), taxed), (dividend(), none)):
        assert booked(step(holding(100), MONDAY, [row], config=config).state) == (0, [50_000])
    # The cells of a table by market reach the loop as the run's market's one.
    with pytest.raises(AssertionError, match="withholding by market"):
        step(holding(100), MONDAY, [dividend()],
             config=SimConfig(withholding={"KR": 0.15, "US": 0.0}))  # fmt: skip
    # A tax in part of a won stops (#1088 rounds it): 100 x 0.5 x 0.15 is 7.5.
    with pytest.raises(CapabilityError, match="withholding other than 0 is not built yet"):
        step(holding(100), MONDAY, [dividend(0.5)], config=taxed)


@pytest.mark.parametrize(
    ("qty", "more", "words"),
    [
        (-10, {}, "on a short holding"),
        (10, {"pay_date": None}, "pay date None"),
        (10, {"pay_date_status": "missing"}, "missing"),
        (10, {"currency": "USD"}, "cash in USD, not KRW"),
        (10, {"cash_per_share": None}, "cash_per_share is None"),
        (-10, {"ts_terms_available": OPEN[3]}, "on a short holding"),  # its amount unknown
    ],
)
def test_what_a_dividend_does_not_book_stops(qty: int, more: dict[str, Any], words: str) -> None:
    with pytest.raises(NotImplementedError, match=words):
        step(holding(qty), MONDAY, [dividend() | more])
    assert booked(step(holding(0), MONDAY, [dividend() | more]).state) == (0, [])


HOURS = dt.timedelta(hours=3)


def waiting(state: AccountState) -> tuple[list[int], list[int]]:
    return state.entitlement_qty.tolist(), state.receivable_amount_minor.tolist()


def test_amount_published_at_a_session_start_is_that_sessions() -> None:
    # #915 Decision 1: 100 shares, 500 won, ex-date Friday, the amount published at exactly
    # Monday's session start: 50,000 receivable at Monday's start, in Monday's decision value.
    for late, monday in ((dt.timedelta(0), ([], [50_000])),
                         (dt.timedelta(microseconds=1), ([100], []))):  # fmt: skip
        rows = [dividend(day=1, ts_terms_available=OPEN[MONDAY] + late)]
        friday = step(holding(100), 1, rows)
        assert (waiting(friday.state), friday.value_minor) == (([100], []), 100 * 10_000)
        result = step(friday.state, MONDAY, rows)
        assert waiting(result.state) == monday
        assert result.value_minor == 100 * 10_000 + sum(monday[1])


def test_amount_published_after_the_pay_date_pays_in_that_session() -> None:
    # Pay date Monday, the amount published on Tuesday after its start: cash at Wednesday's
    # start, receivable and cash in one session (5.6.3 (1) (b), then (c)).
    rows = [dividend(pay=MONDAY, ts_terms_available=OPEN[3] + HOURS)]
    state = step(holding(100), MONDAY, rows).state
    state = step(state, 3, rows).state
    assert (state.cash_minor, waiting(state)) == (0, ([100], []))
    state = step(state, 4, rows).state
    assert (state.cash_minor, waiting(state)) == (50_000, ([], []))


def test_what_an_unknown_amount_leaves_or_stops() -> None:
    # A null amount with null terms is never published here: the entitlement waits, 0 after
    # the fact, and a name never held and never ordered goes through every session (#961).
    never = [dividend(None, ts_terms_available=None)]
    state = step(holding(100), MONDAY, never).state
    assert state.entitlement_amount_minor.tolist() == [0]
    assert waiting(step(state, 3, never).state) == ([100], [])
    assert waiting(step(step(holding(0), MONDAY, never).state, 3, never).state) == ([], [])
    # Before the amount: cancelled where the data after the fact still pays it (it comes back
    # later) is E18; its ex-date moved is E18 too (#1083 Decision 6).
    first = dividend(ts_terms_available=OPEN[4])
    state = step(holding(100), MONDAY, [first]).state
    later = first | {"event_id": "D2", "revision_of": "D", "ts_announced": OPEN[3]}
    with pytest.raises(CapabilityError, match="paid in a later version"):
        step(state, 3, [first, later | {"status": "cancelled"}])
    with pytest.raises(CapabilityError, match="moves the ex-date"):
        step(state, 3, [first, later | {"ts_effective": OPEN[1]}])
    # The E18 of a withholding reaches an entitlement as it is made.
    with pytest.raises(CapabilityError, match="withholding other than 0"):
        step(holding(100), MONDAY, never, config=SimConfig(withholding=0.15))


@pytest.mark.parametrize("kind", ["special_dividend", "return_of_capital"])
def test_the_other_cash_distributions_take_the_same_path(kind: str) -> None:
    # #915 Decision 4: 100 shares at 500 won are 50,000 won, the kind kept on the receivable;
    # an amount published later waits as an entitlement first.
    rows = [dividend() | {"kind": kind}]
    state = step(holding(100), MONDAY, rows).state
    assert (booked(state), state.receivable_kind.tolist()) == (
        (0, [50_000]), [{"special_dividend": 3, "return_of_capital": 4}[kind]])  # fmt: skip
    later = [rows[0] | {"ts_terms_available": OPEN[3]}]
    state = step(holding(100), MONDAY, later).state
    assert waiting(state) == ([100], [])
    assert waiting(step(state, 3, later).state) == ([], [50_000])
    # A later version that says another kind, while it waits, stops.
    other = later[0] | {"event_id": "D2", "revision_of": "D", "kind": "cash_dividend",
                        "ts_announced": OPEN[3], "ts_terms_available": OPEN[4]}  # fmt: skip
    with pytest.raises(NotImplementedError, match="cancelled or changed before its amount"):
        step(state, 3, [*later, other])
    # 15% withheld: a special dividend is 42,500 (#1083 Decision 2); a return of capital has
    # no withholding (5.6.11) and is booked whole.
    taxed = SimConfig(withholding={"KR": 0.15})
    whole = 42_500 if kind == "special_dividend" else 50_000
    assert booked(step(holding(100), MONDAY, rows, config=taxed).state) == (0, [whole])


def later(row: dict[str, Any], known: dt.datetime, **more: Any) -> dict[str, Any]:
    """The version that revises `row`, known and its terms out from `known`."""
    revised = {"event_id": "D2", "revision_of": "D", "ts_announced": known}
    return row | revised | {"ts_terms_available": known} | more


CHANGED = "a version that changes after it took effect"
HELD = {1: 100, MONDAY: 100}  # 100 at the starts of Friday and of Monday, the ex-date


def test_a_booked_dividend_changed_after_its_ex_date() -> None:
    # 100 shares, 500 won booked on Monday, a receivable or (paid Monday) cash; on Tuesday
    # another amount or a cancellation is known: one correction of the difference on the
    # holding of the ex-date, the shares sold since or not (#1083 Decision 1 (a)).
    for pay in (4, MONDAY):
        first = dividend(pay=pay)
        state = step(holding(100), MONDAY, [first]).state
        for change, diff in (({"cash_per_share": 600.0}, 10_000), ({"status": "cancelled"},
                                                                   -50_000)):  # fmt: skip
            for now in (state, dataclasses.replace(state, qty=np.array([0]))):
                result = step(now, 3, [first, later(first, OPEN[3], **change)], HELD)
                assert result.entries == (Event("action_corrections", diff),)
                assert sum(booked(result.state)[1]) + result.state.cash_minor == 50_000 + diff
    # Booked from an entitlement on Tuesday, then amended on Wednesday: corrected too.
    first = dividend(ts_terms_available=OPEN[3])
    state = step(step(holding(100), MONDAY, [first]).state, 3, [first]).state
    result = step(state, 4, [first, later(first, OPEN[4], cash_per_share=600.0)], HELD)
    assert (result.entries, result.state.cash_minor) == (
        (Event("action_corrections", 10_000),),
        60_000,
    )  # paid at Wednesday's start
    # Under a withholding, a booked `net` amount that turns `gross` is another amount: 7,500
    # withheld, the difference corrected.
    net, taxed = dividend(gross_or_net="net"), SimConfig(withholding={"KR": 0.15})
    state = step(holding(100), MONDAY, [net], config=taxed).state
    result = step(state, 3, [net, later(net, OPEN[3], gross_or_net="gross")], HELD, config=taxed)
    assert (result.entries, booked(result.state)) == (
        (Event("action_corrections", -7_500),), (0, [42_500]))  # fmt: skip
    # Nothing held at the ex-date, bought since or never: nothing booked, nothing corrected.
    first = dividend()
    amended = [first, later(first, OPEN[3], cash_per_share=600.0)]
    for now, held_at in ((holding(50), {1: 0, MONDAY: 0}), (holding(0), None)):
        assert booked(step(now, 3, amended, held_at).state) == (0, [])
    # 2: a version known before the ex-date is the one booked, 100 x 600.
    before = [first, later(first, OPEN[1], cash_per_share=600.0)]
    state = step(holding(100), MONDAY, before).state
    assert booked(step(state, 3, before, HELD).state) == (0, [60_000])
    # 3: the version that first gives an unknown amount is the amount published later.
    unknown = dividend(None, ts_terms_available=None)
    given = [unknown, later(unknown, OPEN[3], cash_per_share=500.0)]
    state = step(holding(100), MONDAY, given).state
    assert waiting(step(state, 3, given, HELD).state) == ([], [50_000])
    # Nothing booked changes in a version that says `gross`: no entry. One whose amount is to
    # come leaves what is booked as it is (5.3.3a (4)). Another pay date moves the payment
    # only (Decision 1 (b)): Tuesday's, known at its start, pays then.
    state = step(holding(100), MONDAY, [first]).state
    same = [first, later(first, OPEN[3], gross_or_net="gross")]
    unsaid = [first, later(first, OPEN[3], ts_terms_available=OPEN[4])]  # its amount to come
    for rows in (same, unsaid):
        result = step(state, 3, rows, HELD)
        assert (booked(result.state), result.entries) == ((0, [50_000]), ())
    moved = [first, later(first, OPEN[3], pay_date=DAYS[3])]
    result = step(state, 3, moved, HELD)
    assert (result.entries, booked(result.state)) == ((), (50_000, []))
    # A chain that turns into another kind stops, held or not.
    split = [first, later(first, OPEN[3], kind="split", ratio_num=2, ratio_den=1)]
    with pytest.raises(NotImplementedError, match=CHANGED):
        step(holding(0), 3, split, {1: 0, MONDAY: 0})


def test_dividend_learned_after_the_ex_date_held() -> None:
    # First known on Monday after its start, so first read on Tuesday: held at Monday's start,
    # booked on those 100 shares whatever is held now (5.3.3a (10), #1083): a receivable of
    # 50,000, or an entitlement of 100 while its amount is to come.
    first = dividend(ts_announced=OPEN[MONDAY] + HOURS, ts_terms_available=OPEN[3])
    for row, made in ((first, ([], [50_000])),
                      (first | {"ts_terms_available": OPEN[4]}, ([100], []))):  # fmt: skip
        for qty in (100, 0):
            assert waiting(step(holding(qty), 3, [row], HELD).state) == made
    # Nothing booked, 1: not held at Monday's start, though bought since.
    assert waiting(step(holding(50), 3, [first], {1: 0, MONDAY: 0}).state) == ([], [])
    # 2: nothing held and no order of the name ever, whatever the starts say.
    assert waiting(step(holding(0), 3, [first]).state) == ([], [])
    # 3: known at exactly the ex-date's start: on time, and booked.
    on_time = dividend(ts_announced=OPEN[MONDAY], ts_terms_available=OPEN[MONDAY])
    assert booked(step(holding(100), MONDAY, [on_time]).state) == (0, [50_000])
    # Where the loop is given no starts (a run always gives them), and the name is held or has
    # had an order, it stops without saying which.
    sold = o.add(holding(0), instrument_idx=0, side=Side.SELL, requested_qty=100,
                 decision_price=10_000.0, eligible_from_session=4)  # fmt: skip
    for now in (holding(100), sold):
        with pytest.raises(NotImplementedError, match="without the holdings at its start"):
            step(now, 3, [first])
    # One known in time and only `announced` at its ex-date, held then: E18 (#1083).
    announced = dividend(status="announced")
    rows = [announced, later(announced, OPEN[MONDAY] + HOURS, status="effective")]
    with pytest.raises(CapabilityError) as stopped:
        step(holding(100), 3, rows, HELD)
    assert stopped.value.parts["what"] == (
        "a cash dividend still announced at its ex-date and in effect only later"
    )
    assert stopped.value.parts["more"] == (
        "spec 5.3.3a (3) and (10), 5.6.11 and 6.6 E18; the spec gives no holding for a dividend"
        " announced at its ex-date and in effect after it"
    )


def waiting_split(num: int = 2, den: int = 1, **more: Any) -> dict[str, Any]:
    """A split effective Friday, announced long before, its ratio out at Tuesday's start."""
    terms = {"ts_terms_available": OPEN[3]}
    return event("S", "split", day=1, ratio_num=num, ratio_den=den) | terms | more


FRIDAY = {0: 100, 1: 100}  # 100 at the starts of Thursday and of Friday, the split's day


def test_a_dividend_after_a_split_waiting_for_its_terms() -> None:
    # #915 Decisions 3 and 10: 100 shares, 2-for-1 from Friday, 500 won ex Monday. Monday has
    # an entitlement, out of its value; Tuesday 200 x 500 = 100,000 receivable.
    rows = [waiting_split(), dividend()]
    monday = step(holding(100), MONDAY, rows, FRIDAY)
    assert (waiting(monday.state), monday.value_minor) == (([100], []), 100 * 10_000)
    assert monday.state.entitlement_amount_minor.tolist() == [100_000]  # for the report
    tuesday = step(monday.state, 3, rows, FRIDAY | {MONDAY: 100}).state
    assert (int(tuesday.qty[0]), waiting(tuesday)) == (200, ([], [100_000]))
    # Its amount was public with the ratio, not before (INV-01).
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    assert tuesday.receivable_ts_known.tolist() == [(OPEN[3] - epoch) // dt.timedelta(0, 0, 1)]
    assert booked(step(tuesday, 4, rows).state) == (100_000, [])
    # Decision 11: a pay date of Monday pays 100,000 at once at Tuesday's start.
    paid = [waiting_split(), dividend(pay=MONDAY)]
    state = step(holding(100), MONDAY, paid, FRIDAY).state
    assert booked(state) == (0, [])
    assert booked(step(state, 3, paid, FRIDAY | {MONDAY: 100}).state) == (100_000, [])
    # Another amount while it waits is the amount published later, not a correction.
    amended = [*rows, later(rows[1], OPEN[MONDAY] + HOURS, cash_per_share=600.0)]
    state = step(holding(100), MONDAY, amended, FRIDAY).state
    assert waiting(step(state, 3, amended, FRIDAY | {MONDAY: 100}).state) == ([], [120_000])
    # The split cancelled on Tuesday: no new shares, and 100 x 500.
    off = rows[0] | {"event_id": "S2", "revision_of": "S", "ts_announced": OPEN[3]}
    cancelled = [*rows, off | {"status": "cancelled"}]
    state = step(holding(100), MONDAY, cancelled, FRIDAY).state
    state = step(state, 3, cancelled, FRIDAY | {MONDAY: 100}).state
    assert waiting(state) == ([], [50_000])
    assert state.receivable_ts_known.tolist() == tuesday.receivable_ts_known.tolist()
    # A ratio that turns out unreadable stops nothing on Monday: only the report reads it.
    unread = [waiting_split(ratio_num=None, ratio_den=None), rows[1]]
    state = step(holding(100), MONDAY, unread, FRIDAY).state
    assert state.entitlement_amount_minor.tolist() == [50_000]


@pytest.mark.parametrize(("monday", "shares", "won"), [(150, 250, 125_000), (0, 100, 50_000)])
def test_what_was_traded_since_the_split_stays(monday: int, shares: int, won: int) -> None:
    # 5.3.3a (6): of the Monday close's holding, Friday's 100 become 200 and what was traded
    # since stays: 50 bought make 250 x 500; 100 sold leave 100 x 500.
    rows = [waiting_split(), dividend()]
    state = step(holding(monday), MONDAY, rows, FRIDAY).state
    assert state.entitlement_amount_minor.tolist() == [won]
    state = step(state, 3, rows, FRIDAY | {MONDAY: monday}).state
    assert (int(state.qty[0]), waiting(state)) == (shares, ([], [won]))


def test_a_split_fraction_counts_whole_shares() -> None:
    # Decision 13: 105 shares, 1-for-2, 500 won a new share: 52 shares, 26,000 won.
    rows = [waiting_split(1, 2), dividend()]
    state = step(holding(105), MONDAY, rows, {0: 105, 1: 105}).state
    assert state.entitlement_amount_minor.tolist() == [26_000]
    # Tuesday's conversion itself stops: no price is given for a late split's half share
    # (#914). Without a fraction the run goes on: 104 shares are 52, and 26,000.
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        step(state, 3, rows, {0: 105, 1: 105, MONDAY: 105})
    state = step(holding(104), MONDAY, rows, {0: 104, 1: 104}).state
    state = step(state, 3, rows, {0: 104, 1: 104, MONDAY: 104}).state
    assert (int(state.qty[0]), waiting(state)) == (52, ([], [26_000]))


def test_a_split_first_known_after_the_booking_is_corrected() -> None:
    # #1083 row 7, replacing #915 Decision 12's E18: the split not announced on Monday, so
    # 50,000 is booked on 100 shares, or paid; on Tuesday the split makes them 200: one
    # correction of +50,000, 100,000 owed or paid.
    unknown = waiting_split(ts_announced=None)
    for pay, made in ((4, (0, [100_000])), (MONDAY, (100_000, []))):
        rows = [unknown, dividend(pay=pay)]
        state = step(holding(100), MONDAY, rows, FRIDAY).state
        result = step(state, 3, rows, FRIDAY | {MONDAY: 100})
        assert Event("action_corrections", 50_000) in result.entries
        assert (booked(result.state), result.state.booked_qty.tolist()) == (made, [200])
    # All 100 sold before the ex-date: nothing was booked, and it stops.
    rows = [unknown, dividend()]
    state = step(holding(0), MONDAY, rows, FRIDAY).state
    with pytest.raises(NotImplementedError, match="on shares not booked"):
        step(state, 3, rows, FRIDAY | {MONDAY: 0})
    # An amount not yet out on Monday has nothing booked to correct: 200 x 500 when it is.
    rows = [unknown, dividend(ts_terms_available=OPEN[4])]
    state = step(holding(100), MONDAY, rows, FRIDAY).state
    state = step(state, 3, rows, FRIDAY | {MONDAY: 100}).state
    assert waiting(state) == ([200], [])
    assert booked(step(state, 4, rows).state) == (100_000, [])  # out on the pay date
    # The dividend itself first known late too, on Tuesday: the holdings at Monday's start
    # count the shares before the split, so it stops with E18 rather than book 100 x 500; so
    # too after a split known in time whose ratio is out only on Tuesday.
    late = dividend(ts_announced=OPEN[MONDAY] + HOURS, ts_terms_available=OPEN[3])
    for split in (unknown, waiting_split()):
        with pytest.raises(CapabilityError) as stopped:
            step(holding(100), 3, [split, late], FRIDAY | {MONDAY: 100})
        assert stopped.value.parts["what"] == (
            "a cash dividend first known after its ex-date, after a share event applied late"
        )
        assert stopped.value.parts["more"] == (
            "spec 5.3.3a (6) and (10), 5.6.11 and 6.6 E18; the spec does not say which shares a"
            " dividend learned late is on when a share event before its ex-date was applied"
            " late too"
        )


def test_a_dividend_ex_after_the_ratio_is_out_is_on_the_new_shares() -> None:
    # #969 Decisions, 3: 100 shares, 2-for-1 from Friday, its ratio out Monday noon, 500 won
    # ex Tuesday: both at Tuesday's start, the split first: 200 shares, 100,000 receivable.
    split = waiting_split(ts_terms_available=OPEN[MONDAY] + HOURS)
    rows = [split, dividend(ts_effective=OPEN[3])]
    monday = step(holding(100), MONDAY, rows, FRIDAY).state
    after = step(monday, 3, rows, FRIDAY | {MONDAY: 100}).state
    assert (int(after.qty[0]), *booked(after)) == (200, 0, [100_000])
    # The 100,000 was public with the ratio, not with the dividend's terms in March (INV-01).
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    noon = (OPEN[MONDAY] + HOURS - epoch) // dt.timedelta(microseconds=1)
    assert after.receivable_ts_known.tolist() == [noon]
    # All 100 sold on Monday, at the split's prices: 100 x 2 - 100 are held and earn.
    after = step(holding(0), 3, rows, FRIDAY | {MONDAY: 100}).state
    assert (int(after.qty[0]), *booked(after)) == (100, 0, [50_000])
    # The ratio out at the ex-date's own start; and an amount not out yet is on 200 too.
    on_the_day = waiting_split(ts_terms_available=OPEN[MONDAY])
    after = step(holding(100), MONDAY, [on_the_day, dividend()], FRIDAY).state
    assert (int(after.qty[0]), *booked(after)) == (200, 0, [100_000])
    later_out = dividend(ts_terms_available=OPEN[4])
    after = step(holding(100), MONDAY, [on_the_day, later_out], FRIDAY).state
    assert (waiting(after), after.entitlement_amount_minor.tolist()) == (([200], []), [100_000])


@pytest.mark.parametrize("amount_out", [KNOWN, OPEN[4]])
def test_sold_out_on_the_old_quantity_stops(amount_out: dt.datetime) -> None:
    # #969 Decisions, 4: a 2-for-1 from Friday not announced by Monday's ex-date. The engine
    # sold its 100 and holds 0; a holder in the market sold 100 of 200 and keeps 100.
    rows = [waiting_split(ts_announced=None), dividend(ts_terms_available=amount_out)]
    monday = step(holding(0), MONDAY, rows, FRIDAY).state
    assert (booked(monday), waiting(monday)) == ((0, []), ([], []))
    with pytest.raises(NotImplementedError, match="on shares not booked"):
        step(monday, 3, rows, FRIDAY | {MONDAY: 0})


def test_what_a_split_around_an_ex_date_leaves_open_stops() -> None:
    # Two splits waiting, or no holding given for the split's day.
    two = [waiting_split(), waiting_split() | {"event_id": "T"}, dividend()]
    for rows, held_at, words in ((two, FRIDAY, "two splits waiting"),
                                 ([two[0], two[2]], None, "without the holding")):  # fmt: skip
        with pytest.raises(NotImplementedError, match=words):
            step(holding(100), MONDAY, rows, held_at)
    # A second split of the name since the waiting one, in the account on time or itself first
    # known later: the shares are not computed. The waiting split, and one hours after it.
    after = waiting_split(ts_terms_available=KNOWN, ts_effective=OPEN[1] + HOURS)
    on_time = after | {"event_id": "T"}
    with pytest.raises(NotImplementedError, match="after two share events"):
        step(holding(100), MONDAY, [waiting_split(), on_time, dividend()], FRIDAY)
    unseen = on_time | {"ts_announced": OPEN[3], "ts_terms_available": OPEN[4]}
    rows = [waiting_split(), unseen, dividend()]
    state = step(holding(100), MONDAY, rows, FRIDAY).state
    with pytest.raises(NotImplementedError, match="after two share events"):
        step(state, 3, rows, FRIDAY | {MONDAY: 100})
    # Nothing held when the split took effect: it changes nothing of the 100 bought since.
    rows = [waiting_split(), dividend()]
    assert booked(step(holding(100), MONDAY, rows, {0: 0, 1: 0}).state) == (0, [50_000])
