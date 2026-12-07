"""Spec 5.6.13 and 5.6.12 in the thin run (#916): an observed exit leaves for its terminal
value, and the held exits and cash mergers it does not build stop. X in won; the terminal
session is Monday's."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections import Counter
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState, _delistings, _journal
from nexusbt.contracts import (
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    DecimalRatioPolicy,
    DelistingPolicy,
    ResolvedActions,
    SessionInputs,
    TerminalRule,
    UnknownInclusionPolicy,
)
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


def exit_row(status: str = "unobserved", **more: Any) -> dict[str, Any]:
    """A TDS 5.13 row of X, last traded on Friday and leaving on Monday."""
    return {"delisting_id": "L", "instrument_id": "X", "last_trading_date": DAYS[1],
            "exit_date": DAYS[MONDAY], "ref_date": DAYS[1], "ref_price": 10_000.0,
            "exit_value_status": status, "ret_observed": None,
            "handled_by_event_id": None} | more  # fmt: skip


def merger(**more: Any) -> dict[str, Any]:
    """A cash merger of X at 11,000 won a share, effective at Monday's open."""
    return {"event_id": "M", "instrument_id": "X", "kind": "cash_merger",
            "ts_effective": OPEN[MONDAY], "ts_announced": KNOWN, "ts_terms_available": KNOWN,
            "status": "effective", "revision_of": None,
            "cash_per_share": 11_000.0} | more  # fmt: skip


def late_merger() -> dict[str, Any]:
    """First known an hour after Monday's start: the earlier of the two times is read."""
    known = OPEN[MONDAY] + dt.timedelta(hours=1)
    return merger(ts_announced=known, ts_terms_available=known)


def at(day: int, rows: list[dict[str, Any]]) -> ActionsAt:
    chains = resolve(pa.Table.from_pylist(rows), OPEN[day]).chains if rows else {}
    return ActionsAt(OPEN[day], ResolvedActions(chains))


def step(qty: int, day: int = MONDAY, delistings: tuple[dict[str, Any], ...] = (),
         actions: list[dict[str, Any]] | None = None, held_at: dict[int, int] | None = None,
         config: SimConfig | None = None) -> StepResult:  # fmt: skip
    """Session `day` with `qty` shares of X held at its start."""
    shares, bar = np.array([qty]), np.array([10_000.0])
    state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    starts = tuple((n, OPEN[n], np.array([q])) for n, q in (held_at or {}).items())
    inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0,
                           actions=at(day, actions or []), before=at(day - 1, actions or []),
                           instruments=("X",), prev_mark=bar, calendar=DAYS, currency="KRW",
                           held_at_starts=starts, delistings=delistings)  # fmt: skip
    return step_session(state, inputs, config or SimConfig())


def by_policy(row: dict[str, Any], policy: str, **more: Any) -> StepResult:
    """100 shares of X held into Monday, its terminal session, under `[delisting] policy`."""
    config = SimConfig(delisting_policy=DelistingPolicy(policy))
    return step(100, delistings=(row,), config=config, **more)


def test_unobserved_delisting_held_takes_its_policy_value() -> None:
    # #1084, replacing #916's E18: 100 x 10,000 won and an unobserved exit with no range, so
    # the engine's -1 and 0 (5.6.13): `lo` loses it all, `hi` and `observed_only` keep it.
    # The amount is known at x and paid there, with no pay date (#916 Decisions, 5).
    for policy, cash in (("lo", 0), ("hi", 1_000_000), ("observed_only", 1_000_000)):
        state = by_policy(exit_row(), policy).state
        assert (state.qty.tolist(), state.cash_minor, policy) == ([0], cash, policy)
        # A total loss closes the position with a terminal amount of 0; it does not vanish.
        note = state.journal_kind.tolist().index(_journal.KINDS.index("terminal_entitlement"))
        assert (int(state.journal_amount_minor[note]), int(state.journal_qty_delta[note])) == (
            cash, -100)  # fmt: skip
    # The default reads `ret_policy`, null here: E13, not the last price kept (#1084
    # Decisions, 1); an exit date that is no session makes the next session x.
    for exit_date in (DAYS[MONDAY], dt.date(2024, 3, 30)):
        with pytest.raises(AccountingDataError, match="ret_policy is null under"):
            by_policy(exit_row(exit_date=exit_date), "observed_then_policy")
    assert by_policy(exit_row(ret_policy=-0.3), "observed_then_policy").state.cash_minor == (
        700_000)  # fmt: skip


def test_estimated_delisting_held_takes_its_policy_value() -> None:
    # #1084, replacing #916's E18: the four columns of 5.6.13's table on 1,000,000 won.
    row = exit_row("estimated", ret_policy=-0.3, ret_lo=-0.8, ret_hi=-0.1)
    table = {"observed_then_policy": 700_000, "observed_only": 1_000_000, "lo": 200_000,
             "hi": 900_000}  # fmt: skip
    for policy, cash in table.items():
        assert by_policy(row, policy).state.cash_minor == cash
    # A pay date after x: a receivable of that amount until its session.
    later = by_policy(row | {"pay_date": DAYS[4]}, "lo").state
    assert (later.cash_minor, later.receivable_amount_minor.tolist()) == (0, [200_000])


LAST_PRICE = SimConfig(delisting_policy=DelistingPolicy.LAST_PRICE)


@pytest.mark.parametrize("row", [
    exit_row(), exit_row("estimated", ret_policy=-0.3, ret_lo=-0.8, ret_hi=-0.1),
    exit_row("observed", ret_observed=0.236, pay_date=DAYS[4]),
    exit_row("observed", ret_observed=None),  # no return to read: none is read
])  # fmt: skip
def test_last_price_settles_every_held_exit_at_its_last_close(row: dict[str, Any]) -> None:
    # #924 Decisions, 2 and 3: 100 x 10,000 = 1,000,000 won, whatever the status, where
    # `observed_only` gives 1,236,000 for the observed one. A pay date after x leaves it a
    # receivable until then (Decisions, 5); none, cash at x.
    state = step(100, delistings=(row,), config=LAST_PRICE).state
    owed = state.receivable_amount_minor.tolist()
    assert (state.qty.tolist(), state.cash_minor + sum(owed)) == ([0], 1_000_000)
    assert owed == ([1_000_000] if row.get("pay_date") else [])


def test_last_price_after_a_distribution_past_the_last_trading_date() -> None:
    # G-55 (a): 10 shares, last close 15.13 on Thursday, a liquidating 15.10 ex on Friday
    # booked as a receivable; the terminal value is what is left, 10 x 0.03 = 0.30, also with
    # no inclusion flag, which the other policies stop on (#924 Decisions, 2 and 4).
    row = observed(None, ref_date=DAYS[0], ref_price=15.13, last_trading_date=DAYS[0])
    pay = merger(event_id="D", kind="return_of_capital", ts_effective=OPEN[1],
                 cash_per_share=15.10, pay_date=DAYS[4],
                 price_factor=1 - 15.10 / 15.13)  # fmt: skip
    state, bar, starts = holding(10), np.array([15.13]), [(0, OPEN[0], np.array([10]))]
    for day in (1, MONDAY):
        starts.append((day, OPEN[day], state.qty))
        inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 2,
                               actions=at(day, [pay]), before=at(day - 1, [pay]),
                               instruments=("X",), prev_mark=bar, calendar=DAYS,
                               held_at_starts=tuple(starts), delistings=(row,))  # fmt: skip
        state = step_session(state, inputs, LAST_PRICE).state
    assert (state.qty.tolist(), state.cash_minor) == ([0], 30)
    assert state.receivable_amount_minor.tolist() == [15_100]


def test_delisting_off_its_terminal_session_or_not_held_does_not_stop() -> None:
    assert step(100, 1, (exit_row(),)).state.qty.tolist() == [100]  # before it
    assert step(0, delistings=(exit_row(),)).state.qty.tolist() == [0]
    other = exit_row(instrument_id="Y")  # outside the market block
    assert step(100, delistings=(other,)).state.qty.tolist() == [100]


def observed(ret: float | None = -0.4, **more: Any) -> dict[str, Any]:
    """An observed exit with a `ref_price` of 50 won, no consideration or pay date given."""
    return exit_row("observed", **{"ret_observed": ret, "ref_price": 50.0} | more)


def holding(qty: int, cash_minor: int = 0, order: Side | None = None,
            due: int = MONDAY) -> AccountState:  # fmt: skip
    """`qty` shares of X, and with `order` a market order of 100 on that side due at `due`."""
    shares = np.array([qty])
    state = dataclasses.replace(AccountState.start(1, cash_minor), qty=shares,
                                sellable_qty=shares)  # fmt: skip
    if order is None:
        return state
    return o.add(state, instrument_idx=0, side=order, requested_qty=100, decision_price=50.0,
                 eligible_from_session=due)  # fmt: skip


def run(state: AccountState, day: int, row: dict[str, Any],
        rows: list[dict[str, Any]] | None = None, price: float = 50.0,
        weight: float | None = None,
        starts: tuple[int, ...] = ()) -> StepResult:  # fmt: skip
    """Session `day` through the loop, one instrument at `price`."""
    bar = np.array([price])
    held = tuple((n, OPEN[n], state.qty) for n in starts)
    target = None if weight is None else np.array([weight])
    inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0, target,
                           actions=at(day, rows or []), before=at(day - 1, rows or []),
                           instruments=("X",), prev_mark=bar, calendar=DAYS, currency="KRW",
                           held_at_starts=held, delistings=(row,))  # fmt: skip
    return step_session(state, inputs, SimConfig())


def test_observed_exit_takes_the_account_from_5000_to_3000() -> None:
    friday = run(holding(100), 1, observed())
    monday = run(friday.state, MONDAY, observed(), weight=0.0)
    assert (friday.value_minor, monday.value_minor) == (5_000, 3_000)
    assert (monday.state.qty.tolist(), monday.state.sellable_qty.tolist()) == ([0], [0])
    # No pay date: cash at x itself (#916 Decisions, 5), and so too with one before x.
    for state in (monday.state, run(holding(100), MONDAY, observed(pay_date=DAYS[0])).state):
        assert (state.cash_minor, state.receivable_amount_minor.tolist()) == (3_000, [])
    # The next session books nothing again, and nothing of X is left to stop on.
    assert run(monday.state, 3, observed()).state.cash_minor == 3_000
    # `ret_observed` 0 moves no NAV, and the holding leaves all the same.
    flat = run(holding(100), MONDAY, observed(0.0))
    assert (flat.value_minor, flat.state.qty.tolist()) == (5_000, [0])
    # A pay date after x: a receivable until that session.
    later = run(holding(100), MONDAY, observed(pay_date=DAYS[4])).state
    assert later.receivable_pay_session.tolist() == [4]
    assert run(later, 3, observed()).state.cash_minor == 0


@pytest.mark.parametrize("side", [Side.SELL, Side.BUY])
def test_orders_due_at_the_terminal_open_are_cancelled(side: Side) -> None:
    result = run(holding(100, 5_000, side), MONDAY, observed())
    assert [(e.kind, e.reason, e.qty) for _, e in result.events] == [("CANCELLED", "delisted", 100)]
    assert (result.state.qty.tolist(), result.state.cash_minor) == ([0], 8_000)
    # Nothing held: the order is cancelled too, and nothing is booked.
    bare = run(holding(0, 5_000, Side.BUY), MONDAY, exit_row()).state
    assert bare.order_cancelled_qty.tolist() == [100]
    assert (bare.qty.tolist(), bare.receivable_amount_minor.tolist()) == ([0], [])


def test_order_of_an_exit_a_corporate_action_handles_is_merged() -> None:
    # The exit is the merger's: its order is `CANCELLED(merged)`, as the merger's own pass
    # cancels it, and nothing is valued.
    done = run(holding(0, order=Side.BUY), MONDAY, exit_row(handled_by_event_id="M"))
    assert [(e.kind, e.reason) for _, e in done.events] == [("CANCELLED", "merged")]
    assert done.state.receivable_amount_minor.tolist() == []


def test_held_exit_a_corporate_action_handles_stops() -> None:
    # TDS 5.13: no terminal value; a holding left at the exit is the data's to explain (E13).
    with pytest.raises(AccountingDataError) as left:
        step(100, delistings=(exit_row(handled_by_event_id="M"),))
    assert str(left.value).splitlines()[1:7] == [
        "  layer  data — delistings / column handled_by_event_id",
        "  what   delisting L: handled by corporate action M, but X is still held at its exit",
        "  where  table delistings, key delisting_id=L, column handled_by_event_id",
        "  why    an exit a corporate action handles takes no terminal value, and that action"
        " took no effect on the holding by then (5.6.12, TDS 5.13)",
        "  fix    ask the producer for corporate action M, effective by the exit, or for the"
        " row without handled_by_event_id",
        "  more   spec 5.6.12; TDS 5.13; 6.6 E13"]  # fmt: skip


def test_exit_date_equal_to_the_last_trading_date() -> None:
    # x is the last trading date, Monday, `ref_price` its close: gone at Monday's start, so
    # the sell due at that open does not fill, traded bar or not. 100 x 50 x 0.6 = 3,000.
    row = observed(last_trading_date=DAYS[MONDAY], ref_date=DAYS[MONDAY])
    state = run(holding(100, order=Side.SELL), MONDAY, row).state
    assert (state.qty.tolist(), state.cash_minor) == ([0], 3_000)
    assert state.order_filled_qty.tolist() == [0]


def test_observed_row_without_its_return_E13() -> None:  # noqa: N802 - the error's code
    with pytest.raises(AccountingDataError) as raised:
        run(holding(100), MONDAY, observed(None))
    assert raised.value.code == "E13"
    assert raised.value.parts["what"] == "delisting L: ret_observed is null on an observed row"


def split(day: int = 1, **more: Any) -> dict[str, Any]:
    """A 2-for-1 of X effective at the open of session `day`, Friday's unless given."""
    return merger(event_id="S", kind="split", ts_effective=OPEN[day], cash_per_share=None,
                  ratio_num=2, ratio_den=1) | more  # fmt: skip


def dividend(day: int = 1) -> dict[str, Any]:
    return merger(event_id="D", kind="cash_dividend", ts_effective=OPEN[day],
                  cash_per_share=1.0, pay_date=DAYS[4])  # fmt: skip


def test_split_between_the_reference_date_and_the_exit() -> None:
    # 10 shares, ref_price 15.13 at Thursday's close, a 2-for-1 on Friday, out on Monday:
    # 20 x 7.565 x 0.6 = 90.78, in cents 9,078; on the old price it would be 181.56.
    row = observed(ref_date=DAYS[0], ref_price=15.13, last_trading_date=DAYS[0])
    bar, rows = np.array([7.565]), [split()]
    state, starts = holding(10), [(0, OPEN[0], np.array([10]))]
    for day in (1, MONDAY):
        starts.append((day, OPEN[day], state.qty))
        inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 2,
                               actions=at(day, rows), before=at(day - 1, rows),
                               instruments=("X",), prev_mark=bar, calendar=DAYS,
                               held_at_starts=tuple(starts), delistings=(row,))  # fmt: skip
        state = step_session(state, inputs, SimConfig()).state
        assert state.qty.tolist() == ([20] if day == 1 else [0])
    assert state.cash_minor == 9_078


def test_an_event_ref_price_already_has_is_not_applied_again() -> None:
    # A split and a dividend on `ref_date`, Friday, or before it: 20 x 50 x 0.6 = 600.
    for rows, starts in (([split()], ()), ([dividend()], ()), ([split(0), dividend(0)], (0,))):
        state = run(holding(20), MONDAY, observed(), rows, starts=starts).state
        assert (state.qty.tolist(), state.cash_minor) == ([0], 600)
    # `ref_date` is x itself, its split in `ref_price`, which is x's close.
    row = observed(ref_date=DAYS[MONDAY], last_trading_date=DAYS[MONDAY])
    assert run(holding(20), MONDAY, row, [split(1)]).state.cash_minor == 600


def test_an_amount_published_after_x_reaches_cash_once_when_known() -> None:
    # #1048's stop A: 100 x 50 x (1 - 0.4) = 3,000, public on Tuesday after its start. Monday,
    # x: the holding leaves for an entitlement of unknown amount, out of the decision value;
    # Tuesday the same; Wednesday's start books it and, with no pay date, pays it, once.
    row = observed(ts_value_available=OPEN[3] + dt.timedelta(hours=6))
    monday = run(holding(100), MONDAY, row)
    tuesday = run(monday.state, 3, row)
    for day in (monday, tuesday):
        assert (day.state.qty.tolist(), day.state.cash_minor, day.value_minor) == ([0], 0, 0)
        assert day.state.entitlement_amount_minor.tolist() == [3_000]  # `nav_economic`'s
        assert day.state.receivable_amount_minor.tolist() == []
    wednesday = run(tuesday.state, 4, row).state
    assert (wednesday.cash_minor, wednesday.entitlement_qty.tolist()) == (3_000, [])
    assert wednesday.receivable_amount_minor.tolist() == []
    kinds = [_journal.KINDS[k] for k in wednesday.journal_kind.tolist()]
    assert list(zip(kinds, wednesday.journal_amount_minor.tolist(), strict=True)) == [
        ("terminal_entitlement", 3_000), ("terminal_receivable", 3_000),
        ("receivable_paid", 3_000)]  # fmt: skip
    # A pay date after the publication: a receivable until then.
    later = run(tuesday.state, 4, row | {"pay_date": dt.date(2024, 4, 4)}).state
    assert (later.cash_minor, later.receivable_amount_minor.tolist()) == (0, [3_000])


def test_a_total_loss_published_late_ruins_when_known() -> None:
    # G-134 (b) through the terminal path (#1012, #919: T3.11's): all in X, no cash, its
    # exit's `ret_observed` -1 public on Tuesday after its start. Monday and Tuesday the
    # entitlement of unknown amount is still owed: not ruined at a value of 0. Wednesday's
    # start books 0, nothing is owed, and the sleeve is ruined there.
    row = observed(-1.0, ts_value_available=OPEN[3] + dt.timedelta(hours=6))
    monday = run(holding(100), MONDAY, row)
    tuesday = run(monday.state, 3, row)
    for day in (monday, tuesday):
        assert (day.value_minor, day.state.ruined, day.state.entitlement_qty.tolist()) == (
            0, False, [100])  # fmt: skip
    wednesday = run(tuesday.state, 4, row).state
    assert (wednesday.ruined, wednesday.ruined_session, wednesday.cash_minor) == (True, 4, 0)
    assert wednesday.entitlement_qty.tolist() == []


LATE = KNOWN.replace(month=4, day=3)
CASH_BACK = {"kind": "capital_reduction", "cash_per_share": 1.0}


@pytest.mark.parametrize(("row", "rows", "starts", "what"), [
    (observed(ref_date=DAYS[0]), [split(MONDAY)], (0,), "takes effect in a terminal session"),
    (observed(), [split(ts_terms_available=LATE)], (), "waiting for its terms"),
    (observed(ref_date=DAYS[0]), [split()], (), "without the start of its reference session"),
    (observed(ref_date=DAYS[0]), [dividend()], (0,), "distribution after a delisting"),
    (observed(), [dividend(MONDAY)], (), "a distribution that takes effect in"),  # ex at x
    (observed(ref_date=DAYS[0]), [split() | CASH_BACK], (0,), "with cash or without an exact"),
    # A dividend ex on Friday, after a last trading date of Thursday: not counted twice.
    (observed(last_trading_date=DAYS[0]), [dividend()], (), "ref_date is after its last"),
    (observed(ref_price=0.0), [], (), "ref_price is 0.0"),
    (observed(-1.5), [], (), "terminal amount of -2500.0"),
])  # fmt: skip
def test_observed_exit_not_built_stops(row: dict[str, Any], rows: list[dict[str, Any]],
                                       starts: tuple[int, ...], what: str) -> None:  # fmt: skip
    # Settled alone: the loop's own stops for a share event on a held name come first.
    state, bar = holding(100), np.array([50.0])
    held = tuple((n, OPEN[n], state.qty) for n in starts)
    inputs = SessionInputs(MONDAY, bar, bar, bar, np.ones(1, np.int64), 0,
                           actions=at(MONDAY, rows), before=at(1, rows), instruments=("X",),
                           calendar=DAYS, delistings=(row,), held_at_starts=held)  # fmt: skip
    rule = TerminalRule(DelistingPolicy.OBSERVED_THEN_POLICY, UnknownInclusionPolicy.CONSERVATIVE)
    with pytest.raises(NotImplementedError, match=what):
        _delistings.settle(state, inputs, 0, row, rule, DecimalRatioPolicy.EXCLUDE_INSTRUMENT)


def test_a_terminal_amount_due_at_x_pays_for_a_buy_at_its_open() -> None:
    # #916 Decisions, 5: no cash, X leaving for 3,000, a buy of Y for 2,000 at x's open.
    def both(row: dict[str, Any]) -> StepResult:
        bar = np.array([50.0, 50.0])
        shares = np.array([100, 0])
        state = dataclasses.replace(AccountState.start(2, 0), qty=shares, sellable_qty=shares)
        state = o.add(state, instrument_idx=1, side=Side.BUY, requested_qty=40,
                      decision_price=50.0, eligible_from_session=MONDAY)  # fmt: skip
        inputs = SessionInputs(MONDAY, bar, bar, bar, np.ones(2, np.int64), 0,
                               actions=at(MONDAY, []), before=at(1, []), instruments=("X", "Y"),
                               calendar=DAYS, delistings=(row,))  # fmt: skip
        return step_session(state, inputs, SimConfig())

    paid = both(observed()).state
    assert (paid.cash_minor, paid.qty.tolist()) == (1_000, [0, 40])
    assert paid.receivable_amount_minor.tolist() == []
    # Due after x: a receivable, and the buy is cancelled for lack of cash.
    later = both(observed(pay_date=DAYS[3])).state
    assert (later.cash_minor, later.qty.tolist()) == (0, [0, 0])
    assert later.receivable_amount_minor.tolist() == [3_000]


def test_a_name_left_before_the_session_stops_if_held_or_ordered() -> None:
    # A holding, as one a late event would make, stops; an order a decision made at x or
    # later is `REJECTED(no_instrument)` where it is due (5.6.2, #918's plan).
    with pytest.raises(NotImplementedError, match="after its terminal session"):
        run(holding(5), 3, observed())
    ended, _ = o.cancel(holding(0, order=Side.BUY), 0, "replaced")
    assert run(ended, 3, observed()).state.qty.tolist() == [0]


def test_an_order_for_a_name_gone_is_rejected() -> None:
    # #916's note: X cash-merged on Monday, a decision buys 100 of X due on Tuesday, and the
    # data still has a traded bar of X at 10,000: `REJECTED(no_instrument)`, not 1,000,000
    # spent. The same for X delisted on Monday (an observed exit), and for X merged into Y
    # for shares, or shares and cash, with no delisting row naming the merger (5.6.2).
    bar = np.array([10_000.0])
    shares = {"kind": "stock_merger", "new_instrument_id": "Y", "ratio_num": 1, "ratio_den": 3,
              "ratio_new_per_old": 1 / 3, "cash_per_share": None}  # fmt: skip
    mixed = shares | {"kind": "mixed_merger", "cash_per_share": 500.0}
    for rows, exits in (([merger()], ()), ([], (observed(),)), ([merger(**shares)], ()),
                        ([merger(**mixed)], ())):  # fmt: skip
        inputs = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 0,
                               actions=at(3, rows), before=at(2, rows), instruments=("X",),
                               prev_mark=bar, calendar=DAYS, currency="KRW",
                               delistings=exits)  # fmt: skip
        state = holding(0, 1_000_000, Side.BUY, due=3)
        result = step_session(state, inputs, SimConfig())
        assert [(p.name, e.kind, e.reason, e.qty) for p, e in result.events] == [
            ("SESSION_START", "REJECTED", "no_instrument", 100)]  # fmt: skip
        assert (result.state.cash_minor, result.state.qty.tolist()) == (1_000_000, [0])
        assert [int(result.state.order_cancelled_qty[0]), int(result.state.order_remaining_qty[0])
                ] == [100, 0]  # fmt: skip
        # Due a session later it waits, as an order does, and is rejected on Wednesday.
        waits = step_session(holding(0, 1_000_000, Side.BUY, due=4), inputs, SimConfig())
        assert waits.events == ()
        wednesday = dataclasses.replace(inputs, session=4, actions=at(4, rows),
                                        before=at(3, rows))  # fmt: skip
        assert [(e.kind, e.reason) for _, e in step_session(waits.state, wednesday,
                                                            SimConfig()).events] == [
            ("REJECTED", "no_instrument")]  # fmt: skip


def test_held_delisting_not_built_stops() -> None:
    # A short's terminal obligation is M4's: E18, as a mixed merger's short (#1084).
    with pytest.raises(CapabilityError) as short:
        step(-100, delistings=(exit_row(),))
    assert str(short.value).splitlines()[2:7] == [
        "  what   a held delisting of a short holding is not built yet",
        "  where  delistings, on delisting L of X, read at the session of 2024-04-01",
        "  why    a short owes the terminal amount, an obligation at an exit the engine does"
        " not book yet",
        "  fix    end the run before 2024-04-01",
        "  more   spec 5.6.13 and 6.6 E18"]  # fmt: skip


def test_cash_merger_held_becomes_its_consideration() -> None:
    # 5.6.12: 100 held at Monday's start, 11,000 won a share, no pay date: the holding leaves
    # in one `terminal_entitlement` row, and its 1,100,000 is cash at (c) of Monday.
    done = step(100, actions=[merger()]).state
    assert (done.qty.tolist(), done.cash_minor) == ([0], 1_100_000)
    kinds = [_journal.KINDS[k] for k in done.journal_kind.tolist()]
    assert kinds == ["terminal_entitlement", "receivable_paid"]
    assert (int(done.journal_qty_delta[0]), int(done.journal_amount_minor[0])) == (-100, 1_100_000)
    assert done.journal_event_chain_id.to_pylist() == ["M", "M"]
    # a merger's consideration takes no policy id: the manifest counts none (5.6.13)
    rule = TerminalRule(DelistingPolicy.LO, UnknownInclusionPolicy.CONSERVATIVE)
    assert _delistings.policy_sources(done, (), rule) == (Counter(), Counter())
    # A pay date two sessions on: a receivable until then, out of cash, in the economic value.
    owed = step(100, actions=[merger(pay_date=DAYS[MONDAY + 2])]).state
    assert (owed.cash_minor, owed.receivable_amount_minor.tolist()) == (0, [1_100_000])
    assert owed.receivable_pay_session.tolist() == [MONDAY + 2]


def test_cash_merger_first_known_late_books_the_holding_then() -> None:
    # #1084 Decisions, 8 (5.3.3a (10)): 100 held at Monday's start, a cash merger effective
    # then and first known an hour later: at Tuesday's start the 100 leave and 1,100,000 is
    # booked, paid at (c) of Tuesday with no pay date.
    done = step(100, 3, actions=[late_merger()], held_at={1: 100, MONDAY: 100}).state
    assert (done.qty.tolist(), done.cash_minor) == ([0], 1_100_000)
    kinds = [_journal.KINDS[k] for k in done.journal_kind.tolist()]
    assert (kinds, done.journal_session.tolist()) == (
        ["terminal_entitlement", "receivable_paid"], [3, 3])  # fmt: skip


def test_cash_merger_held_stops() -> None:
    # No cash_per_share: E13, no amount assumed and no waiting state (Decisions, 9).
    with pytest.raises(AccountingDataError) as missing:
        step(100, actions=[merger(ts_terms_available=OPEN[4], cash_per_share=None)])
    assert str(missing.value).splitlines() == [
        "AccountingDataError [E13] corporate_actions",
        "  layer  data — corporate_actions / column cash_per_share",
        "  what   cash_merger M of X: cash_per_share is null on a held name",
        "  where  table corporate_actions, key event_id=M, column cash_per_share",
        "  why    a held cash merger's consideration is q x cash_per_share, and the engine"
        " assumes no amount for it (5.6.1, 5.6.12)",
        "  fix    ask the producer for cash_per_share, or end the run before 2024-04-01",
        "  more   spec 5.6.1 and 5.6.12; 6.6 E13"]  # fmt: skip
    # First known after its effective session, held then and sold since: E18, not chosen.
    with pytest.raises(CapabilityError) as late:
        step(0, 3, actions=[late_merger()], held_at={1: 100, MONDAY: 100})
    assert str(late.value).splitlines()[2:7] == [
        "  what   a held cash merger read after its effective session, traded since, is not"
        " built yet",
        "  where  corporate_actions, on cash_merger M of X, read at the session of 2024-04-02",
        "  why    5.3.3a (10) books the holding at its start, and the shares traded since have"
        " no consideration to take",
        "  fix    end the run before 2024-04-02",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    # Paid in another currency than the sleeve's: E18, naming no ticket (Decisions, 10).
    with pytest.raises(CapabilityError) as other:
        step(100, actions=[merger(currency="USD")])
    assert str(other.value).splitlines()[2:7] == [
        "  what   a held cash merger paid in USD, not KRW, is not built yet",
        "  where  corporate_actions, on cash_merger M of X, read at the session of 2024-04-01",
        "  why    its cash would be booked in the sleeve's currency without a rate",
        "  fix    end the run before 2024-04-01",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip


def test_cash_merger_not_held_does_not_stop() -> None:
    # #916 Decisions, 2: on time with its cash out or not, and one read late.
    for row in (merger(), merger(ts_terms_available=OPEN[4], cash_per_share=None)):
        assert step(0, actions=[row]).state.qty.tolist() == [0]
    for held_at in ({1: 0, MONDAY: 0}, None):  # no order ever: not held, the starts or none
        assert step(0, 3, actions=[late_merger()], held_at=held_at).state.qty.tolist() == [0]


def test_cash_merger_not_held_cancels_its_orders() -> None:
    # #916 Decisions, 6: nothing held, a buy of 100 due at the effective open, a traded bar:
    # cancelled, no fill. So too with its cash not yet published, and read late.
    pending = merger(ts_terms_available=OPEN[4], cash_per_share=None)
    for day, rows in ((MONDAY, [merger()]), (MONDAY, [pending]), (3, [late_merger()])):
        bar = np.array([10_000.0])
        inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0,
                               actions=at(day, rows), before=at(day - 1, rows),
                               instruments=("X",), calendar=DAYS,
                               held_at_starts=((1, OPEN[1], np.array([0])),
                                               (MONDAY, OPEN[MONDAY], np.array([0]))))  # fmt: skip
        result = step_session(holding(0, 2_000_000, Side.BUY, day), inputs, SimConfig())
        gone = [(e.kind, e.reason, e.qty) for _, e in result.events]
        assert gone == [("CANCELLED", "merged", 100)]
        assert (result.state.qty.tolist(), result.state.cash_minor) == ([0], 2_000_000)


def test_cash_merger_not_built_stops() -> None:
    with pytest.raises(CapabilityError) as short:
        step(-100, actions=[merger()])
    assert str(short.value).splitlines()[2:7] == [
        "  what   a held cash_merger of a short holding is not built yet",
        "  where  corporate_actions, on cash_merger M of X, read at the session of 2024-04-01",
        "  why    a short owes the merger's cash per share, an obligation at an exit the"
        " engine does not book yet",
        "  fix    end the run before 2024-04-01",
        "  more   spec 5.6.12 and 6.6 E18"]  # fmt: skip
    # Read late with no start given, the name having had an order: the loop's `Feed` gives
    # every start, so a caller that gives none breaks its contract (#1084 Decisions, 16).
    state = o.add(AccountState.start(1, 0), instrument_idx=0, side=Side.SELL, requested_qty=100,
                  decision_price=10_000.0, eligible_from_session=4)  # fmt: skip
    bar, rows = np.array([10_000.0]), [late_merger()]
    inputs = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(3, rows),
                           before=at(MONDAY, rows), instruments=("X",), calendar=DAYS)  # fmt: skip
    with pytest.raises(AssertionError, match="no holding of its effective start given"):
        step_session(state, inputs, SimConfig())
