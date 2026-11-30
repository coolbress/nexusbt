"""Spec 5.6.13 and 5.6.12 in the thin run (#916): an observed exit leaves for its terminal
value, and the held exits and cash mergers it does not build stop. X in won; the terminal
session is Monday's."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import (
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    DelistingPolicy,
    ResolvedActions,
    SessionInputs,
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
    return step_session(state, None, inputs, config or SimConfig())


def test_unobserved_delisting_held_E18() -> None:  # noqa: N802 - plan's name
    with pytest.raises(CapabilityError) as raised:
        step(100, delistings=(exit_row(),))
    assert str(raised.value) == (
        "CapabilityError [E18]\n"
        "  layer  config — delistings delisting L\n"
        "  what   a held delisting whose exit value is unobserved is not built yet\n"
        "  where  delistings, on delisting L of X, read at the session of 2024-04-01\n"
        "  why    5.6.13 values it by [delisting] policy, and going on would keep the holding"
        " at its last price\n"
        "  fix    end the run before 2024-04-01\n"
        "  more   spec 5.6.13 and 6.6 E18; ticket T3.11")  # fmt: skip
    # An exit date that is no session: the first session after it is the terminal one.
    with pytest.raises(CapabilityError, match="read at the session of 2024-04-01"):
        step(100, delistings=(exit_row(exit_date=dt.date(2024, 3, 30)),))


def test_estimated_delisting_held_E18() -> None:  # noqa: N802 - beside the plan's
    # #916 Decisions, 1: under every policy, `observed_only` and a given range included.
    row = exit_row("estimated", ret_policy=-0.3, ret_lo=-0.8, ret_hi=-0.1)
    for policy in DelistingPolicy:
        with pytest.raises(CapabilityError, match="exit value is estimated is not built"):
            step(100, delistings=(row,), config=SimConfig(delisting_policy=policy))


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
    return step_session(state, None, inputs, SimConfig())


def test_observed_exit_takes_the_account_from_5000_to_3000() -> None:
    friday = run(holding(100), 1, observed())
    monday = run(friday.state, MONDAY, observed(), weight=0.0)
    assert (friday.value_minor, monday.value_minor) == (5_000, 3_000)
    assert (monday.state.qty.tolist(), monday.state.sellable_qty.tolist()) == ([0], [0])
    assert monday.state.receivable_amount_minor.tolist() == [3_000]
    # The next session: the amount is cash, and nothing of X is left to stop on.
    after = run(monday.state, 3, observed()).state
    assert (after.cash_minor, after.receivable_amount_minor.tolist()) == (3_000, [])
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
    assert (result.state.qty.tolist(), result.state.cash_minor) == ([0], 5_000)
    # Nothing held: the order is cancelled too, and nothing is booked.
    bare = run(holding(0, 5_000, Side.BUY), MONDAY, exit_row()).state
    assert bare.order_cancelled_qty.tolist() == [100]
    assert (bare.qty.tolist(), bare.receivable_amount_minor.tolist()) == ([0], [])


def test_order_of_an_exit_a_corporate_action_handles_stops() -> None:
    # `merged` or `delisted` for its order is not chosen.
    with pytest.raises(NotImplementedError, match="an order of a name whose exit"):
        run(holding(0, order=Side.BUY), MONDAY, exit_row(handled_by_event_id="M"))


def test_exit_date_equal_to_the_last_trading_date() -> None:
    # x is the last trading date, Monday, `ref_price` its close: gone at Monday's start, so
    # the sell due at that open does not fill, traded bar or not. 100 x 50 x 0.6 = 3,000.
    row = observed(last_trading_date=DAYS[MONDAY], ref_date=DAYS[MONDAY])
    state = run(holding(100, order=Side.SELL), MONDAY, row).state
    assert (state.qty.tolist(), state.cash_minor) == ([0], 0)
    assert state.order_filled_qty.tolist() == [0]
    assert state.receivable_amount_minor.tolist() == [3_000]


def test_observed_row_without_its_return_E13() -> None:  # noqa: N802 - the error's code
    with pytest.raises(AccountingDataError) as raised:
        run(holding(100), MONDAY, observed(None))
    assert raised.value.code == "E13"
    assert raised.value.parts["what"] == "delisting L: ret_observed is null on an observed row"


#: A split and a cash dividend of X that took effect on Friday, the dividend's pay date later.
SPLIT = merger(event_id="S", kind="split", ts_effective=OPEN[1], cash_per_share=None,
               ratio_num=2, ratio_den=1)  # fmt: skip
PAID = merger(event_id="D", kind="cash_dividend", ts_effective=OPEN[1], cash_per_share=1.0,
              pay_date=DAYS[4])  # fmt: skip
LATE = KNOWN.replace(month=4, day=3)


@pytest.mark.parametrize(("row", "rows", "what"), [
    (observed(ts_value_available=LATE), [], "published after the start"),
    (observed(), [SPLIT], "with a share event or a cash distribution"),
    (observed(), [SPLIT | {"ts_terms_available": LATE}], "with a share event or a cash"),
    (observed(), [PAID], "with a share event or a cash distribution"),
    (observed(ref_price=0.0), [], "ref_price is 0.0"),
    (observed(-1.5), [], "terminal amount of -2500.0"),
])  # fmt: skip
def test_observed_exit_not_built_stops(row: dict[str, Any], rows: list[dict[str, Any]],
                                       what: str) -> None:  # fmt: skip
    with pytest.raises(NotImplementedError, match=what):
        run(holding(100), MONDAY, row, rows)


def test_a_buy_that_cash_cuts_stops_while_the_terminal_amount_is_due() -> None:
    # Y's buy of 4,000 at x's open, X leaving for 3,000. With 4,000 in cash it fills whatever
    # the 3,000 is by then; with 1,000, whether the 3,000 pays for it is not decided.
    def both(cash: int, row: dict[str, Any]) -> StepResult:
        bar = np.array([50.0, 50.0])
        shares = np.array([100, 0])
        state = dataclasses.replace(AccountState.start(2, cash), qty=shares, sellable_qty=shares)
        state = o.add(state, instrument_idx=1, side=Side.BUY, requested_qty=80,
                      decision_price=50.0, eligible_from_session=MONDAY)  # fmt: skip
        inputs = SessionInputs(MONDAY, bar, bar, bar, np.ones(2, np.int64), 0,
                               actions=at(MONDAY, []), before=at(1, []), instruments=("X", "Y"),
                               calendar=DAYS, delistings=(row,))  # fmt: skip
        return step_session(state, None, inputs, SimConfig())

    assert both(4_000, observed()).state.qty.tolist() == [0, 80]
    with pytest.raises(NotImplementedError, match="a buy cut by cash with a terminal amount"):
        both(1_000, observed())
    # A total loss: 0 is due, and the buy is cut the same either way.
    assert both(1_000, observed(-1.0)).state.qty.tolist() == [0, 20]
    # Due later than x: the buy is cut to the cash, as any is.
    assert both(1_000, observed(pay_date=DAYS[3])).state.qty.tolist() == [0, 20]


def test_a_name_left_before_the_session_stops_if_held_or_ordered() -> None:
    # An order a decision made at x or later, and a holding, as one a late event would make.
    for state in (holding(0, order=Side.BUY, due=3), holding(5)):
        with pytest.raises(NotImplementedError, match="after its terminal session"):
            run(state, 3, observed())
    ended, _ = o.cancel(holding(0, order=Side.BUY), 0, "replaced")
    assert run(ended, 3, observed()).state.qty.tolist() == [0]


@pytest.mark.parametrize(("qty", "row", "what"), [
    (-100, exit_row(), "short holding"),
    (100, exit_row(handled_by_event_id="M"), "a corporate action handles"),
])  # fmt: skip
def test_held_delisting_not_built_stops(qty: int, row: dict[str, Any], what: str) -> None:
    with pytest.raises(NotImplementedError, match=what):
        step(qty, delistings=(row,))


def test_cash_merger_held_E18() -> None:  # noqa: N802 - plan's name
    with pytest.raises(CapabilityError) as raised:
        step(100, actions=[merger()])
    assert str(raised.value) == (
        "CapabilityError [E18]\n"
        "  layer  config — corporate_actions cash_merger M\n"
        "  what   a held cash merger is not built yet\n"
        "  where  corporate_actions, on cash_merger M of X, read at the session of 2024-04-01\n"
        "  why    5.6.12 turns the holding into a receivable of q x cash_per_share, and going"
        " on would keep it at its last price\n"
        "  fix    end the run before 2024-04-01\n"
        "  more   spec 5.6.12 and 6.6 E18; ticket T3.11")  # fmt: skip
    # Its cash not yet published: it still takes effect, and is not passed over.
    with pytest.raises(CapabilityError, match="a held cash merger"):
        step(100, actions=[merger(ts_terms_available=OPEN[4], cash_per_share=None)])
    # First known after its effective session: held then, sold since, E18 too.
    with pytest.raises(CapabilityError, match="a held cash merger"):
        step(0, 3, actions=[late_merger()], held_at={1: 100, MONDAY: 100})


def test_cash_merger_not_held_does_not_stop() -> None:
    # #916 Decisions, 2: on time with its cash out or not, and one read late.
    for row in (merger(), merger(ts_terms_available=OPEN[4], cash_per_share=None)):
        assert step(0, actions=[row]).state.qty.tolist() == [0]
    for held_at in ({1: 0, MONDAY: 0}, None):  # no order ever: not held, the starts or none
        assert step(0, 3, actions=[late_merger()], held_at=held_at).state.qty.tolist() == [0]


def test_cash_merger_not_built_stops() -> None:
    with pytest.raises(NotImplementedError, match="cash merger of a short holding"):
        step(-100, actions=[merger()])
    # Read late, nothing held now, and the starts say the name was: E18 above. Where they do
    # not say and the name has had an order, it stops without saying which.
    state = o.add(AccountState.start(1, 0), instrument_idx=0, side=Side.SELL, requested_qty=100,
                  decision_price=10_000.0, eligible_from_session=4)  # fmt: skip
    bar, rows = np.array([10_000.0]), [late_merger()]
    inputs = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(3, rows),
                           before=at(MONDAY, rows), instruments=("X",), calendar=DAYS)  # fmt: skip
    with pytest.raises(NotImplementedError, match="without the holding then"):
        step_session(state, None, inputs, SimConfig())
