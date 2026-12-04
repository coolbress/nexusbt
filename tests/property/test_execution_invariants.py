"""Spec 8.3's P-NAV, P-BRIDGE and P-QTY (INV-06, INV-18; T3.16a, #922) through the session
loop on `_markets`' random markets, long only and without costs, flows or interest, which are
not built.

`test_P_BRIDGE_events_on_no_trade_days` (T3.22a, #917): X, in cents, is halted from the day
after its last close, and share events and cash distributions take effect at random. Each
day's bridge rows add to the change of `nav_economic`, valued by `accounting.value`, which
reads the loop's own stale price function; `distributions` is what the events' terms give, a
split's fraction paid at the last close times the factors of the events before it (5.6.10),
and a run stops where one of those still waits for its amount."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from fractions import Fraction
from typing import Any

import numpy as np
import pyarrow as pa
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from nexusbt.accounting import AccountState, FxView, Marks, Valuation, bridge, value
from nexusbt.accounting._marks import micros
from nexusbt.api._daily import daily_table
from nexusbt.api._tables import account_events_table, orders_table
from nexusbt.contracts import ActionsAt, DecisionGrid, ResolvedActions, SessionInputs
from nexusbt.data._calendar import Calendar
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution import _orders as o
from nexusbt_tds.actions import resolve
from property import _markets as m

pytestmark = pytest.mark.property
DAYS = tuple(dt.date(2020, 1, d) for d in (3, 6, 7, 8, 9, 10, 13, 14))
OPEN = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)
CLOSE = dt.timedelta(hours=6)
HALTED = range(1, 6)  # the sessions without a bar

SPLITS = st.tuples(st.just("split"), st.sampled_from([(2, 1), (3, 1), (5, 4), (1, 2), (1, 3)]))
#: A distribution: its amount as a percent of the stale price, its publication (0: before the
#: run; else that many sessions after its ex-date), and the sessions from there to the pay date.
PAID = st.tuples(st.sampled_from(["cash_dividend", "special_dividend", "return_of_capital"]),
                 st.tuples(st.integers(1, 15), st.sampled_from([0, 1, 3]),
                           st.integers(0, 2)))  # fmt: skip
DAY = st.one_of(st.none(), SPLITS, PAID)


def cents(amount: float) -> int:
    """Half up, with 5.6.1's tolerance; no amount here is negative."""
    return math.floor(amount * 100 + 0.5 + 1e-6)


def events(drawn: list[Any], last: float) -> list[dict[str, Any]]:
    """The `corporate_actions` rows of `drawn`, one session each from session 1 on."""
    rows, price = [], last
    for n, found in zip(HALTED, drawn, strict=True):
        if found is None:
            continue
        kind, terms = found
        row = {"event_id": f"E{n}", "instrument_id": "X", "kind": kind, "ts_effective": OPEN[n],
               "ts_announced": OPEN[0], "ts_terms_available": OPEN[0], "status": "effective",
               "revision_of": None, "cash_per_share": None, "pay_date": None,
               "ratio_num": None, "ratio_den": None}  # fmt: skip
        if kind == "split":
            num, den = terms
            row |= {"ratio_num": num, "ratio_den": den, "price_factor": den / num}
        else:
            percent, late, wait = terms
            amount = price * percent / 100
            row |= {"cash_per_share": amount, "price_factor": 1 - amount / price,
                    "pay_date": DAYS[n + wait],
                    "ts_terms_available": OPEN[min(n + late, 7)] if late else OPEN[0]}  # fmt: skip
        price *= row["price_factor"]
        rows.append(row)
    return rows


def at(n: int, rows: list[dict[str, Any]]) -> ActionsAt:
    chains = resolve(pa.Table.from_pylist(rows), OPEN[n]).chains if rows else {}
    return ActionsAt(OPEN[n], ResolvedActions(chains))


@given(st.integers(1, 1_000), st.integers(100, 100_000),
       st.lists(DAY, min_size=len(HALTED), max_size=len(HALTED)))  # fmt: skip
# a fraction's cash, an amount published late, and one paid at its ex-date
@example(7, 100_000, [("split", (1, 3)), ("cash_dividend", (10, 1, 0)), None,
                      ("return_of_capital", (5, 0, 0)), ("split", (2, 1))])  # fmt: skip
# #917 Decisions 7 and 8: a fraction at the start the amount is out, and one before it is
@example(1, 100_000, [("cash_dividend", (10, 1, 4)), ("split", (1, 3)), None, None, None])
@example(1, 100_000, [("cash_dividend", (10, 3, 2)), ("split", (1, 3)), None, None, None])
@settings(max_examples=60)
def test_P_BRIDGE_events_on_no_trade_days(qty: int, last_cents: int,  # noqa: N802 - plan's name
                                          drawn: list[Any]) -> None:  # fmt: skip
    last = last_cents / 100
    rows = events(drawn, last)
    held = np.array([qty])
    state = dataclasses.replace(AccountState.start(1, 0), qty=held, sellable_qty=held)
    closes = Marks(np.zeros(1, np.int32), np.array([last]), np.array([micros(OPEN[0] + CLOSE)]),
                   2, np.array([micros(OPEN[0])]), None, ("X",))  # fmt: skip

    def valued(n: int, of: AccountState) -> Valuation:
        marks = dataclasses.replace(closes, actions=at(n, rows))
        return value(of, marks, FxView(), asof=OPEN[n] + CLOSE)

    before, mark = valued(0, state), np.array([last])
    none, by_day = np.array([np.nan]), {r["ts_effective"]: r for r in rows}
    for n in HALTED:
        row, shares = by_day.get(OPEN[n]), int(state.qty[0])
        expected, waits = 0, False
        if row is not None and row["kind"] == "split":
            ratio = Fraction(row["ratio_num"], row["ratio_den"])
            fraction = shares * ratio % 1
            earlier = [r for r in rows if r["ts_effective"] < OPEN[n]]
            price = last * math.prod(sorted(r["price_factor"] for r in earlier))
            waits = bool(fraction) and any(r["ts_terms_available"] > OPEN[n] for r in earlier)
            expected = cents(float(fraction / ratio) * price)
        elif row is not None:
            expected = cents(shares * row["cash_per_share"])
        inputs = SessionInputs(n, none, none, none, np.ones(1, np.int64), 2, None,
                               np.array([2], np.int8), actions=at(n, rows),
                               before=at(n - 1, rows), instruments=("X",), prev_mark=mark,
                               calendar=DAYS, currency="USD",
                               after_the_fact=at(len(DAYS) - 1, rows).actions,
                               last_close=np.array([last]),
                               last_close_open_us=np.array([micros(OPEN[0])]))  # fmt: skip
        if waits:  # Decisions, 8: the run ends here
            with pytest.raises(NotImplementedError, match="without a previous raw close"):
                step_session(state, inputs, SimConfig())
            return
        result = step_session(state, inputs, SimConfig())
        state, mark = result.state, result.mark
        after = valued(n, state)
        day = bridge(before, after, result.entries)
        assert day.total == after.nav_economic - before.nav_economic
        assert day.distributions == expected
        pending = int(state.entitlement_amount_minor.sum())
        worth = result.value_minor
        assert (after.decision_value, after.nav_economic) == (worth, worth + pending)
        before = after


@given(drawn=m.MARKET)
def test_P_NAV(drawn: m.Drawn) -> None:  # noqa: N802 - spec 10.1's name
    """Every session, `nav_economic` is the cash, each holding at its valuation price and the
    distributions not yet paid, to the cent, each worked out from the events' terms and the
    fills (`_markets.expected`); money and quantities are int64."""
    _, result, _, rows = m.run(drawn)
    for step, want in zip(result.steps, m.expected(drawn, result, rows), strict=True):
        state = step.state
        for column in (state.qty, state.receivable_amount_minor, state.entitlement_amount_minor,
                       state.journal_amount_minor):  # fmt: skip
            assert column.dtype == np.int64
        assert type(state.cash_minor) is int
        assert (state.qty.tolist(), state.cash_minor) == (want.qty, want.cash)
        pending = int(state.entitlement_amount_minor.sum())
        assert int(state.receivable_amount_minor.sum()) + pending == want.owed
        assert step.value_minor + pending == want.nav


@given(drawn=m.MARKET)
def test_P_BRIDGE(drawn: m.Drawn) -> None:  # noqa: N802 - spec 10.1's name
    """Every session, the saved run's bridge row (`daily_table`, from its `account_events`)
    adds to the change of `nav_economic` with no difference, with splits and distributions on
    halted days too: `price_pnl` the change of the positions and the fills' cash,
    `distributions` and `rounding` what the events' terms give, the other lines 0."""
    view, result, initial, rows = m.run(drawn)
    opens = np.array([t.replace(tzinfo=None) for t in m.OPEN], "datetime64[us]")
    closes = tuple(t + CLOSE for t in m.OPEN)
    shut = np.array([t.replace(tzinfo=None) for t in closes], "datetime64[us]")
    calendar = Calendar("US", "US", np.array(m.DAYS, "datetime64[D]"), opens, shut,
                        np.arange(m.N), np.timedelta64(0, "us"))  # fmt: skip
    grid = DecisionGrid("US", "US", "US_close", m.DAYS[0], m.DAYS[-1], m.DAYS, closes)
    ids = [f"US:{day:%Y%m%d}:US_close" for day in m.DAYS]
    orders = orders_table(result, view, calendar, grid, ids, initial)
    events = account_events_table(orders, result, view, calendar, "US", initial)
    daily = daily_table(events, orders, result, view, m.DAYS, m.DAYS[:-1], initial).to_pylist()
    nav, positions = drawn.cash, 0
    for row, want in zip(daily, m.expected(drawn, result, rows), strict=True):
        lines = {k[7:]: v for k, v in row.items() if k.startswith("bridge_")}
        assert sum(lines.values()) == row["nav_economic"] - nav
        assert row["nav_economic"] == want.nav
        distributions = m.cents(sum(raw for _, raw in want.booked))
        assert lines == dict.fromkeys(lines, 0) | {
            "price_pnl": want.positions - positions + want.fills,
            "distributions": distributions,
            "rounding": sum(amount for amount, _ in want.booked) - distributions,
        }
        nav, positions = want.nav, want.positions


def check_quantities(state: AccountState) -> None:
    """INV-18 over the whole order table."""
    asked, filled = state.order_requested_qty, state.order_filled_qty
    gone, left = state.order_cancelled_qty, state.order_remaining_qty
    assert (asked == filled + gone + left).all()
    assert min((q.min(initial=0) for q in (asked, filled, gone, left)), default=0) >= 0
    ends = [o.Status.FILLED, o.Status.CANCELLED, o.Status.EXPIRED, o.Status.REJECTED]
    assert not left[np.isin(state.order_status, ends)].any()
    exits = state.order_purpose == o.Purpose.EXIT
    assert not (exits & (state.order_status == o.Status.EXPIRED)).any()


@given(drawn=m.MARKET)
def test_P_QTY(drawn: m.Drawn) -> None:  # noqa: N802 - spec 10.1's name
    """After every order event and every phase of a run with random targets, halts, splits and
    expiries, `requested = filled + cancelled + remaining`, none below 0 (INV-18)."""
    _, result, _, _ = m.run(drawn)
    for step in result.steps:
        for _, event in step.events:
            if event.order_seq == o.NO_ORDER:
                continue
            assert event.quantities is not None
            asked, filled, gone, left = event.quantities
            assert asked == filled + gone + left
            assert min(event.quantities) >= 0
        for state in step.after:
            check_quantities(state)
