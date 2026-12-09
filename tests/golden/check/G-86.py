"""G-86 by arithmetic only (spec 8.2, 5.5.2): the order of risk rules changes the result.

Run it: `uv run python tests/golden/check/G-86.py` prints, per rule application, the multiplier
it gave, the volatility `vol_cap` read and the three weights after it. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`); the square root is the only function
beyond arithmetic. The three names are independent with volatility 0.2.
"""

from math import sqrt
from typing import Any

SIGMA = 0.2
CAP_X, MAX_VOL = 0.5, 0.10
Book = tuple[float, float, float]  # the weights of A, B (sector X) and C (sector Y)


def group_caps(book: Book) -> tuple[float, Book]:
    """m = max / G_X for the names of X when G_X is over the cap; C is alone in Y and under it."""
    a, b, c = book
    m = CAP_X / (a + b) if a + b > CAP_X else 1.0
    return m, (a * m, b * m, c)


def sigma_p(book: Book) -> float:
    """Independent names: sqrt(sum (w x sigma)^2) with the weights coming into the rule."""
    a, b, c = book
    return sqrt((a * SIGMA) ** 2 + (b * SIGMA) ** 2 + (c * SIGMA) ** 2)


def vol_cap(book: Book) -> tuple[float, Book]:
    """m = max_vol / sigma_p for every name when sigma_p is over it."""
    sp = sigma_p(book)
    m = MAX_VOL / sp if sp > MAX_VOL else 1.0
    return m, (book[0] * m, book[1] * m, book[2] * m)


def row(order: str, step: int, rule: str, m: float, sp: float | None, book: Book) -> dict[str, Any]:
    return {"order": order, "step": step, "rule": rule, "m": round(m, 6),
            "sigma_p": None if sp is None else round(sp, 6),
            "A": round(book[0], 6), "B": round(book[1], 6), "C": round(book[2], 6)}  # fmt: skip


START: Book = (0.4, 0.4, 0.2)
# group_caps first, then vol_cap: sigma_p is read after the cut.
M1, AFTER_1 = group_caps(START)
M2, AFTER_2 = vol_cap(AFTER_1)
# vol_cap first, then group_caps: sigma_p is read on the full book.
M3, AFTER_3 = vol_cap(START)
M4, AFTER_4 = group_caps(AFTER_3)
assert AFTER_2 != AFTER_4  # the two orders end at different books

ROWS = (
    row("group_caps_first", 1, "group_caps", M1, None, AFTER_1),
    row("group_caps_first", 2, "vol_cap", M2, sigma_p(AFTER_1), AFTER_2),
    row("vol_cap_first", 1, "vol_cap", M3, sigma_p(START), AFTER_3),
    row("vol_cap_first", 2, "group_caps", M4, None, AFTER_4),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
