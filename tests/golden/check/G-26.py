"""G-26 by arithmetic only (spec 8.2, 5.6.12): two lapsed rights in the report; `fail` is E12.

Run it: `uv run python tests/golden/check/G-26.py` prints one row per policy. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, won.
"""

from fractions import Fraction

first = int(100 * 10_000 * (1 - Fraction("0.95")))  # q x prev_close x (1 - price_factor)
second = int(30 * 20_000 * (1 - Fraction("0.90")))

ROWS = (
    {"rights": "lapse", "qty_T00261": 100, "qty_T00262": 30, "rights_lapsed": 2,
     "rights_lapsed_value_minor": first + second, "error": None},
    {"rights": "fail", "qty_T00261": None, "qty_T00262": None, "rights_lapsed": 0,
     "rights_lapsed_value_minor": 0, "error": "E12"},  # stops at the start of 04-01
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
