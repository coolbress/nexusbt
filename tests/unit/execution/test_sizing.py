"""Spec 5.6.7 "Quantities fixed at the decision" and 5.6.1's whole shares (T3.4, #911; the
three cases of #875). Every expected quantity is written by hand."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import yaml

from nexusbt.accounting._shares import floor_lot, floor_shares
from nexusbt.execution._orders import Side
from nexusbt.execution._sizing import order_legs, target_shares

pytestmark = pytest.mark.unit


def shares(weights: list[float], value_minor: int, prices: list[float], minor_unit: int,
           lot: int = 1, **more: float) -> list[int]:  # fmt: skip
    lots = np.full(len(weights), lot, np.int64)
    found: list[int] = target_shares(np.array(weights), value_minor, np.array(prices, np.float64),
                                     lots, minor_unit, **more).tolist()  # fmt: skip
    return found


def test_order_is_target_minus_holding() -> None:
    def legs(target: list[int], held: list[int]) -> list[tuple[int, Side, int]]:
        return order_legs(np.array(target), np.array(held))

    assert legs([120], [100]) == [(0, Side.BUY, 20)]  # 100 held, target 120: one buy of 20
    assert legs([120], [120]) == []  # 0 means no order
    assert legs([0], [100]) == [(0, Side.SELL, 100)]  # not in the target: T = 0
    assert legs([-30], [-50]) == [(0, Side.BUY_TO_COVER, 20)]
    # Long 10 to short 5 is two orders, the reducing one first (5.6.2's example).
    assert legs([-5], [10]) == [(0, Side.SELL, 10), (0, Side.SELL_SHORT, 5)]
    assert legs([7], [-3]) == [(0, Side.BUY_TO_COVER, 3), (0, Side.BUY, 7)]
    # Sells before buys, whatever the instruments' order.
    assert legs([40, 0], [0, 25]) == [(1, Side.SELL, 25), (0, Side.BUY, 40)]


def test_target_shares_from_a_weight() -> None:
    assert shares([1.0], 1_000_000, [50.0], 2) == [200]  # V 10,000.00 at 50.00
    assert shares([1 / 3] * 3, 30_000, [100.0] * 3, 2) == [1, 1, 1]  # V 300.00 at 100.00
    assert shares([-0.5, 0.0], 1_000_000, [50.0, np.nan], 2) == [-100, 0]  # signed; 0 unread
    assert shares([1.0], 1_000_000, [50.0], 2, cost_reserve_bps=100.0) == [198]  # 9,900 / 50
    # 5.6.1's example: 0.57 x 100000 / 1000 is 56.99999999999999 in float64 and 57 shares.
    assert shares([0.57], 100_000, [1_000.0], 0) == [57]
    assert shares([0.57], 100_000, [1_000.0], 0, lot=10) == [50]
    assert floor_shares(np.array([56.99999999999999, 56.9999, 0.0])).tolist() == [57, 56, 0]
    assert floor_lot(np.array([57.0, 9.0]), np.array([10, 10])).tolist() == [50, 0]
    bad = ((1.0, 0, 50.0), (1.0, -1, 50.0), (1.0, 1_000_000, 0.0), (1.0, 1_000_000, np.nan),
           (np.nan, 1_000_000, 50.0))  # fmt: skip
    for weight, value_minor, price in bad:
        with pytest.raises(AssertionError, match="sizing needs V > 0, a weight and a positive"):
            shares([weight], value_minor, [price], 2)


def test_whole_shares_and_leftover_cash() -> None:
    # Cash 1,000,000 won and three equal targets, 333,333.33 won each.
    third = [1 / 3] * 3
    assert shares(third, 1_000_000, [700_000.0] * 3, 0) == [0, 0, 0]  # 0.47 of a share
    assert order_legs(np.zeros(3, np.int64), np.zeros(3, np.int64)) == []  # so no order
    bought = shares(third, 1_000_000, [70_000.0] * 3, 0)
    assert bought == [4, 4, 4]  # 4.76 shares
    assert 1_000_000 - sum(q * 70_000 for q in bought) == 160_000  # left as cash


def test_floor_shares_no_lost_share() -> None:
    """G-53 (d): weight 0.57 of 100,000 won at 1,000 is 57 shares; the float quotient is
    56.99999999999999, and a plain floor would lose a share (5.6.1)."""
    path = Path(__file__).parents[2] / "golden/cases/G-53.yaml"
    case = yaml.safe_load(path.read_text(encoding="utf-8"))
    given = case["input"]["d"]
    [row] = [r for r in case["expected"] if r["part"] == "d"]
    assert (given, row["shares"], row["wrong"]) == (
        {"weight": 0.57, "decision_value": 100_000, "price": 1_000, "lot": 1}, 57, 56)  # fmt: skip
    quotient = given["weight"] * given["decision_value"] / given["price"]
    assert (quotient < 57, int(np.floor(quotient))) == (True, row["wrong"])
    sized = shares([given["weight"]], given["decision_value"], [given["price"]], 0, given["lot"])
    assert sized == [row["shares"]]
    # Within 1e-6 of a whole number and no further: 56.999999 is 57 shares, 56.99999 is 56.
    assert floor_shares(np.array([57 - 1e-6, 57 - 1e-5, 57 + 1e-6])).tolist() == [57, 56, 57]
