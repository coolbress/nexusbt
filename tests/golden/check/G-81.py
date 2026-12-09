"""G-81 by arithmetic only (spec 8.2, 5.5.1a): the four terms of `vol_target`'s k.

Run it: `uv run python tests/golden/check/G-81.py` prints, per part, sigma_p, k, the gross and the
collateral need. No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`);
the square root is the only function beyond arithmetic. All names are independent with sigma 0.2,
so sigma_p^2 is the sum of (w x 0.2)^2.
"""

from math import inf, sqrt
from typing import Any

SIGMA = 0.2
G_MAX = 1.0  # min(1, max_gross) with max_gross 1


def sigma_p(w1: float, w2: float) -> float:
    return sqrt((w1 * SIGMA) ** 2 + (w2 * SIGMA) ** 2)


def need(long: float, short: float, c: float) -> float:
    """Sum w+ plus c x sum |w-|: what the book asks of the feasible region L + c S <= 1."""
    return long + c * short


def k_of(target: float, sp: float, long: float, short: float, c: float, cap: float = inf) -> float:
    """The four terms: target, G_max over gross, `cap` over the largest |w| (inf: no cap), fourth.

    `cap` here is already max_weight / max|w|, so the third term is the argument itself.
    """
    return min(target / sp, G_MAX / (long + short), cap, 1 / need(long, short, c))


def part(name: str, sp: float, k: float, long: float, short: float, c: float) -> dict[str, Any]:
    """One row; two long names share `long` equally, so each ends with k x long / 2."""
    long_only = short == 0.0
    return {"part": name, "sigma_p": round(sp, 6), "k": round(k, 6),
            "weight_each": round(k * long / 2, 6) if long_only else None,
            "cash": round(1 - k * long, 6) if long_only else None,
            "gross": round(k * (long + short), 6),
            "collateral_need": round(k * need(long, short, c), 6)}  # fmt: skip


SP_HALF = sigma_p(0.5, 0.5)  # 0.141421
SP_FOUR = sigma_p(0.4, 0.4)  # 0.113137; (d)'s short leg has the same size, so the same sigma_p
K_A = k_of(0.10, SP_HALF, 1.0, 0.0, 1.0)  # two names at 0.5, no shorts: c does not enter
K_B = k_of(0.30, SP_HALF, 1.0, 0.0, 1.0)
K_C = k_of(0.50, SP_FOUR, 0.8, 0.0, 1.0, cap=0.4 / 0.4)  # max_weight 0.4 over the largest 0.4
K_D = k_of(0.50, SP_FOUR, 0.4, 0.4, 1.5)  # A +0.4, B -0.4, collateral ratio 1.5, no max_weight
# Without the fourth term (d)'s k is the least of the other terms: 4.419417 and G_max / 0.8.
K_D_WITHOUT = min(0.50 / SP_FOUR, G_MAX / 0.8)
assert need(0.4, 0.4, 1.5) * K_D_WITHOUT > 1.0  # 1.25: `blocked(collateral)` for the short sale

ROWS = (
    {**part("a", SP_HALF, K_A, 1.0, 0.0, 1.0), "k_without_fourth": None},
    {**part("b", SP_HALF, K_B, 1.0, 0.0, 1.0), "k_without_fourth": None},
    {**part("c", SP_FOUR, K_C, 0.8, 0.0, 1.0), "k_without_fourth": None},
    {**part("d", SP_FOUR, K_D, 0.4, 0.4, 1.5), "k_without_fourth": round(K_D_WITHOUT, 6)},
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
