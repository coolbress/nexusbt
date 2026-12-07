"""G-59 by arithmetic only (spec 8.2, 5.6.7): the small-trade threshold and the rebalance band.

Run it: `uv run python tests/golden/check/G-59.py` prints one line per order intent, or per
instrument that gets none. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Weights are exact fractions, so 0.49 x 1,000 is 490.
"""

from fractions import Fraction
from math import floor
from typing import Any

V = 10_000_000  # won, the sleeve's decision value
P = 10_000  # won, every instrument's price at the decision
BAND = Fraction(5, 100)
MIN_VALUE = 300_000  # won


def target_qty(weight: str) -> int:
    """T_i = sign(w) x floor_lot(|w| x V / P), lot 1 (5.6.7)."""
    w = Fraction(weight)
    return (1 if w >= 0 else -1) * floor(abs(w) * V / P)


def row(part: str, name: str, held: int, weight: str, order: int, side: Any,
        event: Any) -> dict[str, Any]:  # fmt: skip
    return {"part": part, "instrument": name, "held_qty": held,
            "target_weight": float(Fraction(weight)), "target_qty": target_qty(weight),
            "order_qty": order, "side": side, "event": event}  # fmt: skip


def banded(part: str, name: str, held: int, weight: str, mode: str) -> dict[str, Any]:
    """5.6.7 (b): inside |w_held - w| <= b x |w| no order; outside, to the edge or the target."""
    w, w_held = Fraction(weight), Fraction(held * P, V)
    if abs(w_held - w) <= BAND * abs(w):
        return row(part, name, held, weight, 0, None, "order_suppressed(band)")
    edge = w * (1 + BAND) if w_held > w else w * (1 - BAND)  # the nearer side
    goal = floor(edge * V / P) if mode == "edge" else target_qty(weight)
    return row(part, name, held, weight, goal - held, "sell" if goal < held else "buy", None)


def small(part: str, name: str, held: int, weight: str) -> dict[str, Any]:
    """5.6.7 (a): a held, same-sign rebalance worth less than the threshold is not made."""
    delta = target_qty(weight) - held
    assert held > 0, "not a new entry"
    assert target_qty(weight) > 0, "neither a full exit nor a flip"
    assert abs(delta) * P < MIN_VALUE
    return row(part, name, held, weight, 0, None, "order_suppressed(small)")


# (d) a new entry and a full exit, and (e) a sign change, are worth less than the threshold
# and exempt (5.6.7): they are ordered as they are.
assert abs(target_qty("0.01") - 0) * P < MIN_VALUE
assert abs(0 - 5) * P < MIN_VALUE
assert abs(target_qty("-0.005") - 5) * P < MIN_VALUE
# V in (d) and (e) is the holdings at P plus the cash.
assert (520 + 470 + 5) * P + 50_000 == V
assert 5 * P + 9_950_000 == V

ROWS = (
    banded("a", "A", 520, "0.5", "edge"),
    banded("a", "B", 480, "0.5", "edge"),
    banded("b", "A", 560, "0.5", "edge"),
    banded("b", "B", 440, "0.5", "edge"),
    banded("c", "A", 560, "0.5", "target"),
    banded("c", "B", 440, "0.5", "target"),
    small("d", "A", 520, "0.5"),
    small("d", "B", 470, "0.49"),
    row("d", "C", 0, "0.01", target_qty("0.01") - 0, "buy", None),
    row("d", "D", 5, "0", 0 - 5, "sell", None),
    # (e) Delta = -5 - 5 crosses 0: reduce to 0, then open the short (5.6.7).
    row("e", "E", 5, "-0.005", 0 - 5, "sell", None),
    row("e", "E", 5, "-0.005", target_qty("-0.005") - 0, "sell_short", None),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
