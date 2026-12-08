"""Costs. Spec 5.6.7 "Buy cash allocation", step (2): when the scaled orders still need more
than the cash, the one with the highest fill ratio gives up a share first (T3.5d, #913). At
zero cost the need is the rounded price alone, and half a minor unit a share makes the scaled
orders overshoot. Spec 5.6.8 and 4.7: the cost formulas of one fill and the cost table's
coverage (T3.8, #1085). Expected values are written by hand."""

from __future__ import annotations

import csv
import math
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import STATUTORY, CostProfilePolicy, CostTableError, SessionInputs
from nexusbt.execution import SimConfig, _step, step_session
from nexusbt.execution._costs import (
    Components,
    CostRow,
    abdi_ranaldo,
    bps,
    check_coverage,
    half_spread_bps,
    impact,
    per_share,
    realistic,
    sigma,
    statutory,
)

pytestmark = pytest.mark.unit
TABLE = Path(__file__).parents[3] / "src" / "nexusbt" / "resources" / "costs" / "default_v1.csv"


def test_trim_order_highest_fill_ratio_first() -> None:
    # Three buys at 0.5 won a share (minor unit 1 won), cash 4 won: A and B of 4 shares, C of
    # 2. They need 2 + 2 + 1 = 5, so k = 0.8: 3, 3 and 1 share (3.2, 3.2 and 1.6 floored),
    # which need 2 + 2 + 1 = 5 again, since 1.5 and 0.5 round half up. Fill ratios 3/4, 3/4 and
    # 1/2: A and B are the highest, and the tie goes to the lower instrument, A. With A at 2
    # the need is 1 + 2 + 1 = 4, within the cash.
    wanted, prices = np.array([4, 4, 2]), np.array([0.5, 0.5, 0.5])
    lot, where = np.ones(3, np.int64), np.arange(3, dtype=np.int32)
    assert _step.need(np.array([3, 3, 1]), prices, 0).tolist() == [2, 2, 1]
    assert _step.allocate(wanted, prices, lot, where, 4, 0).tolist() == [2, 3, 1]
    # Not the order the orders were made in: with the rows the other way round, each
    # instrument still gets the same shares (A 2, B 3, C 1), where "the last order loses"
    # would give C 0 and "the first row loses" would move the cut with the rows.
    for rows in ([2, 1, 0], [1, 2, 0], [0, 2, 1]):
        got = _step.allocate(wanted[rows], prices[rows], lot, where[rows], 4, 0)
        assert dict(zip(where[rows].tolist(), got.tolist(), strict=True)) == {0: 2, 1: 3, 2: 1}
    # The ratio before the instrument: with A asking for 2 and B and C for 4, k = 0.8 gives 1,
    # 3 and 3 (1.6 and 3.2 floored), which need 1 + 2 + 2 = 5. The ratios are 1/2, 3/4 and 3/4,
    # so B gives up a share, not A, the lowest instrument: 1 + 1 + 2 = 4.
    assert _step.allocate(np.array([2, 4, 4]), prices, lot, where, 4, 0).tolist() == [1, 2, 3]
    # A share is given up only while the need is above the cash: with C asking for 1 share,
    # k = 4/5 leaves C at 0 (0.8 floored) and A and B at 3, which need 2 + 2 = 4, the cash.
    assert _step.allocate(np.array([4, 4, 1]), prices, lot, where, 4, 0).tolist() == [3, 3, 0]


def shipped_rows() -> list[CostRow]:
    with TABLE.open(encoding="utf-8") as f:
        return [CostRow(r["country"], r["market"], r["side"], r["component"], float(r["bps"]),
                        float(r["min_amount"]), date.fromisoformat(r["valid_from"]),
                        date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
                        r["verified"] == "true")
                for r in csv.DictReader(f)]  # fmt: skip


def test_bps_from_the_users_value() -> None:
    """The replacement of `test_provisional_bps_from_pack` (#1085 Decisions, 2 and 8): the
    user's bp, booked as the component `bps`; kappa multiplies it."""
    # 990 x 10,000 = 9,900,000 won at 5 bp: 4,950. A sale of 1,234,567 won at 25 bp: 3,086.4175.
    assert bps(9_900_000, 5) == Components(bps=4_950.0)
    sale = bps(1_234_567, 25)
    assert sale.unrounded == pytest.approx(3_086.4175)
    assert sale.minor(0)["bps"] == 3_086
    assert bps(9_900_000, 5, kappa=2).bps == 9_900.0
    assert bps(9_900_000, 5, kappa=0) == Components()


def test_per_share_min() -> None:
    # 100 shares at $0.001: 0.10 < the $1 minimum; 5,000 shares: $5.
    assert per_share(100, 0.001, 1.0) == Components(commission=1.0)
    assert per_share(-5_000, 0.001, 1.0).commission == pytest.approx(5.0)  # a sale, too
    assert per_share(5_000, 0.001, 1.0).minor(2)["commission"] == 500  # cents


def test_abdi_ranaldo_known_value() -> None:
    """Every session at high 101, low 99, close 100: c - eta = -ln(0.9999)/2 on each pair, so
    S = sqrt(4 (c - eta)^2) = -ln(0.9999) = 1.000050003e-4, and S/2 x 1e4 = 0.500025 bp."""
    high, low, close = (np.full(22, v) for v in (101.0, 99.0, 100.0))
    assert abdi_ranaldo(high, low, close) == pytest.approx(-math.log(0.9999), rel=1e-12)
    hs, floored = half_spread_bps(high, low, close, 0.0, 200.0)
    assert hs == pytest.approx(0.500025, rel=1e-6)
    assert not floored
    assert half_spread_bps(high, low, close, 5.0, 200.0) == (5.0, False)  # the KR floor
    assert half_spread_bps(high, low, close, 0.0, 0.1) == (0.1, False)  # the cap


def test_spread_floor_without_high_low() -> None:
    nan, close = np.full(22, np.nan), np.full(22, 100.0)
    assert half_spread_bps(nan, nan, close, 5.0, 200.0) == (5.0, True)
    # 10 sessions give 9 pairs, under the 10 the estimate needs
    high, low = np.full(10, 101.0), np.full(10, 99.0)
    assert math.isnan(abdi_ranaldo(high, low, close[:10]))
    assert half_spread_bps(high, low, close[:10], 1.0, 200.0) == (1.0, True)


def test_general_impact_equals_sqrt_default() -> None:
    """a2 = 0.5, a3 = 1, one fill: N x Y x sigma x sqrt(q/ADV). 1,000 shares at 10,000 won,
    sigma 0.02, ADV 100,000: 10,000,000 x 0.5 x 0.02 x sqrt(0.01) = 10,000 won."""
    assert impact(10_000.0, 0.02, 100_000, 0, 1_000) == pytest.approx(10_000.0)
    root = 10_000.0 * 1_000 * 0.5 * 0.02 * math.sqrt(1_000 / 100_000)
    assert impact(10_000.0, 0.02, 100_000, 0, 1_000, y=0.5, a2=0.5, a3=1.0) == pytest.approx(root)
    assert impact(10_000.0, 0.02, 100_000, 0, 1_000, kappa=2) == pytest.approx(20_000.0)


def test_sigma_of_log_returns() -> None:
    # Closes 100, 110, 99: returns ln 1.1 = 0.0953102 and ln 0.9 = -0.1053605; with ddof 1 the
    # standard deviation of two values is their distance over sqrt(2): 0.2006707 / 1.4142136.
    assert sigma(np.array([100.0, 110.0, 99.0])) == pytest.approx(0.1418956, rel=1e-6)
    assert math.isnan(sigma(np.array([100.0, 110.0])))  # one return
    # A close at 0 is no price: its two returns drop out, leaving 100 -> 110 and 110 -> 99.
    assert sigma(np.array([100.0, 110.0, 99.0, 0.0])) == pytest.approx(0.1418956, rel=1e-6)


def test_split_order_pays_the_same_impact() -> None:
    """#311: two fills of 500 in one session pay what one fill of 1,000 pays, before rounding,
    at any a2; a sale's quantity is counted by its size."""
    for a2 in (0.5, 0.3, 1.0):
        first = impact(10_000.0, 0.02, 100_000, 0, 500, a2=a2)
        second = impact(10_000.0, 0.02, 100_000, 500, 500, a2=a2)
        assert first + second == pytest.approx(impact(10_000.0, 0.02, 100_000, 0, 1_000, a2=a2))
        assert second > first  # the later fill pays the steeper part
    assert impact(10_000.0, 0.02, 100_000, 0, -1_000) == pytest.approx(10_000.0)
    sold = impact(10_000.0, 0.02, 100_000, -500, -500)  # a sale's quantities as signed
    assert sold == pytest.approx(impact(10_000.0, 0.02, 100_000, 500, 500))
    # A sale's amount as a negative number still books a deduction, never an inflow.
    signed = realistic(-1_000_000, commission_bps=1.5, min_amount=0, tax_bps=18, other_bps=0,
                       half_spread_bps=5, impact_cost=0)  # fmt: skip
    assert signed == Components(commission=150.0, tax=1_800.0, spread=500.0)
    assert (bps(-1_000, 25), statutory(-1_000, 18, 0)) == (bps(1_000, 25), statutory(1_000, 18, 0))


def test_realistic_and_statutory_components() -> None:
    # A KR sale of 1,000,000 won: commission 1.5 bp = 150, tax 18 bp = 1,800, half spread 5 bp
    # = 500, and the impact as given.
    got = realistic(1_000_000, commission_bps=1.5, min_amount=0, tax_bps=18, other_bps=0,
                    half_spread_bps=5, impact_cost=123.4)  # fmt: skip
    assert got == Components(commission=150.0, tax=1_800.0, spread=500.0, impact=123.4)
    small = realistic(10_000, commission_bps=1.5, min_amount=100, tax_bps=0, other_bps=0,
                      half_spread_bps=0, impact_cost=0)  # fmt: skip
    assert small.commission == 100  # the table's minimum: 1.5 won < 100 won
    # A US sale of $50,000 with a Section 31 row of 0.278 bp: $1.39, booked as `other`.
    zero = dict.fromkeys(("commission", "tax", "spread", "impact", "bps"), 0)
    assert statutory(50_000, 0, 0.278).minor(2) == zero | {"other": 139}
    assert (bps(1_000, 5) + statutory(1_000, 18, 0)).unrounded == pytest.approx(2.3)


def test_components_rounded_to_minor_units() -> None:
    """INV-06: each component rounded once, half up, to an integer of the minor unit; the value
    before rounding kept (`unrounded`)."""
    got = Components(commission=1.5, tax=2.4999, spread=0.5, impact=1_234.56, other=0.0, bps=7.0)
    assert got.minor(0) == {"commission": 2, "tax": 2, "spread": 1, "impact": 1_235,
                            "other": 0, "bps": 7}  # fmt: skip
    assert all(type(v) is int for v in got.minor(0).values())
    assert got.unrounded == pytest.approx(1_246.0599)  # not 1,247, the sum of the rounded
    # Dollars in cents: $0.005 is half a cent, up; $0.0049 is less, down.
    assert Components(tax=0.005, other=0.0049).minor(2) == {
        "commission": 0, "tax": 1, "spread": 0, "impact": 0, "other": 0, "bps": 0}  # fmt: skip


def test_coverage_E23() -> None:  # noqa: N802 - the name the issue gives
    """`realistic` with the shipped table, which holds no verified row (0 of 48), is refused,
    not read as zero: E23 names each empty (country, period, side, component)."""
    rows = shipped_rows()
    assert len(rows) == 48
    assert not any(r.verified for r in rows)
    with pytest.raises(CostTableError) as caught:
        check_coverage(rows, "KR", ["KOSPI", "KOSDAQ"], date(2015, 1, 2), date(2015, 12, 30))
    assert caught.value.code == "E23"
    assert caught.value.parts["what"] == (
        "the cost table has no verified rows for (KR, 2015, buy, commission),"
        " (KR, 2015, sell, commission), (KR, 2015, sell, tax)")  # fmt: skip
    assert caught.value.parts["fix"] == "use bps(), or add verified rows to costs/*.csv"
    # Verified rows covering every day pass; one that ends before the run's end leaves a gap.
    every = [
        CostRow("KR", "*", side, part, 1.0, 0.0, date(2015, 1, 1), date(2016, 1, 1), True)
        for side, part in (("buy", "commission"), ("sell", "commission"), ("sell", "tax"))
    ]
    check_coverage(every, "KR", ["KOSPI", "KOSDAQ"], date(2015, 1, 2), date(2015, 12, 30))
    short = [*every[:2], CostRow("KR", "KOSPI", "sell", "tax", 18.0, 0.0, date(2015, 1, 1),
                                 date(2015, 7, 1), True)]  # fmt: skip
    with pytest.raises(CostTableError, match=r"no verified rows for \(KR, 2015, sell, tax\)\n"):
        check_coverage(short, "KR", ["KOSPI"], date(2015, 1, 2), date(2015, 12, 30))


def test_bps_booked_at_the_fill() -> None:
    """5.6.8 `bps` under the loop: the buy's 5 bp and the sale's 25 bp, each a deduction apart
    from the fill's cash, and the buy's need counting its cost (5.6.7)."""
    config = SimConfig(cost_profile=CostProfilePolicy.BPS, bps={"buy": 5.0, "sell": 25.0})
    price, one = np.array([10_000.0]), np.ones(1, np.int64)
    state = AccountState.start(1, 10_000_000)

    def session(t: int, weight: float | None) -> SessionInputs:
        target = None if weight is None else np.array([weight])
        return SessionInputs(t, price, price, price, one, 0, target)

    fills = []
    for t, weight in enumerate((1.0, None, 0.0, None)):
        step = step_session(state, session(t, weight), config)
        state = step.state
        fills += [(e.qty, e.cash_minor, dict(e.costs), e.cost_unrounded, state.cash_minor)
                  for _, e in step.events if e.kind == "fill"]  # fmt: skip
    # All in at 10,000 won: 1,000 shares need 10,000,000 + 5,000 of cost, above the cash, so
    # 999 are bought: 9,990,000 + 4,995 = 9,994,995, leaving 5,005. Sold at 10,000: 9,990,000
    # in, 24,975 (25 bp) out: 5,005 + 9,965,025 = 9,970,030.
    zero = dict.fromkeys(("commission", "tax", "spread", "impact", "other"), 0)
    assert fills == [
        (999, -9_990_000, zero | {"bps": 4_995}, 4_995.0, 5_005),
        (999, 9_990_000, zero | {"bps": 24_975}, 24_975.0, 9_970_030),
    ]
    # The default `none` books nothing: the same buy takes all 1,000 shares.
    none = step_session(step_session(AccountState.start(1, 10_000_000), session(0, 1.0),
                                     SimConfig()).state, session(1, None), SimConfig())  # fmt: skip
    assert [(e.qty, e.costs) for _, e in none.events if e.kind == "fill"] == [(1_000, ())]
    assert none.state.cash_minor == 0
    # In cents (minor unit 2): $1,000 all in at $10.01 is 99 shares, 99,099 cents, and 5 bp of
    # it 49.5495 cents, booked 50: 99,149 out of 100,000 leaves 851.
    cents, dollar = np.array([10.01]), AccountState.start(1, 100_000)
    decided = step_session(dollar, SessionInputs(0, cents, cents, cents, one, 2, np.ones(1)),
                           config).state  # fmt: skip
    bought = step_session(decided, SessionInputs(1, cents, cents, cents, one, 2), config)
    (fill,) = [e for _, e in bought.events if e.kind == "fill"]
    assert (fill.qty, fill.cash_minor, dict(fill.costs)["bps"]) == (99, -99_099, 50)
    assert fill.cost_unrounded == pytest.approx(49.5495)
    assert bought.state.cash_minor == 851


def test_statutory_booked_at_the_fill() -> None:
    """5.6.8's statutory charges, under every profile but `realistic` while `statutory` is on
    (#841, ADR 0057; #1085 Decision 5): the session's verified rate of the fill's side, its
    own component; a buy with no buy row pays none."""
    price, one = np.array([10_000.0]), np.ones(1, np.int64)
    sale_tax = np.array([[0.0, 0.0, 18.0, 0.0]])  # STATUTORY: buy tax, buy other, sale's two

    def cash_after(config: SimConfig) -> tuple[int, list[dict[str, int]]]:
        state, paid = AccountState.start(1, 10_000_000), []
        for t, weight in enumerate((1.0, None, 0.0, None)):
            target = None if weight is None else np.array([weight])
            inputs = SessionInputs(t, price, price, price, one, 0, target, statutory_bps=sale_tax)
            step = step_session(state, inputs, config)
            state = step.state
            paid += [dict(e.costs) for _, e in step.events if e.kind == "fill"]
        return state.cash_minor, paid

    # `none`: 1,000 shares bought with no cost (none booked), sold for 10,000,000 less 18 bp,
    # 18,000.
    zero = dict.fromkeys(("commission", "tax", "spread", "impact", "other", "bps"), 0)
    assert cash_after(SimConfig()) == (9_982_000, [{}, zero | {"tax": 18_000}])
    assert cash_after(SimConfig(statutory=False)) == (10_000_000, [{}, {}])
    # `bps` on top: 999 shares as in the test above, sold for 9,990,000 less 24,975 (25 bp)
    # and 17,982 (18 bp): 5,005 + 9,947,043 = 9,952,048.
    both = SimConfig(cost_profile=CostProfilePolicy.BPS, bps={"buy": 5.0, "sell": 25.0})
    assert cash_after(both) == (9_952_048, [zero | {"bps": 4_995},
                                            zero | {"bps": 24_975, "tax": 17_982}])  # fmt: skip


def test_buy_statutory_counts_in_the_allocation() -> None:
    """A verified buy row's tax and fee are in the buy's need (5.6.7): 10,000,000 won all in at
    10,000 with 7 bp of tax and 3 bp of fee buys 999 shares, 9,990,000 + 6,993 + 2,997 =
    9,999,990, leaving 10; 1,000 would need 10,010,000."""
    price, one = np.array([10_000.0]), np.ones(1, np.int64)
    rates = np.zeros((1, len(STATUTORY)))
    rates[0, STATUTORY.index(("buy", "tax"))] = 7.0
    rates[0, STATUTORY.index(("buy", "other"))] = 3.0
    state = AccountState.start(1, 10_000_000)
    for t, weight in enumerate((1.0, None)):
        target = None if weight is None else np.array([weight])
        step = step_session(state, SessionInputs(t, price, price, price, one, 0, target,
                                                 statutory_bps=rates), SimConfig())  # fmt: skip
        state = step.state
    (fill,) = [e for _, e in step.events if e.kind == "fill"]
    paid = dict(fill.costs)
    assert (fill.qty, paid["tax"], paid["other"], state.cash_minor) == (999, 6_993, 2_997, 10)


def test_need_rounds_each_component() -> None:
    """5.6.7: `need` rounds each cost component once, as the fill books it. One share at 1,001
    won with 5 bp of `bps` and 5 bp of tax: 1,001 + 0.5005 -> 1 + 0.5005 -> 1, so 1,003, where
    one rounding of the 10 bp would give 1,002."""
    one, price = np.array([1]), np.array([1_001.0])
    assert _step.need(one, price, 0, np.array([[5.0, 5.0]])).tolist() == [1_003]
    assert _step.need(one, price, 0, np.array([[10.0]])).tolist() == [1_002]
    assert _step.need(one, price, 0).tolist() == [1_001]
