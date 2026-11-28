"""G-129 by arithmetic only (spec 8.2, 4.4): a price that is not positive.

Run it: `uv run python tests/golden/check/G-129.py` prints one line per fact. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Amounts in cents; most rows are what
the run records, held here as 8.2 writes them.
"""

from typing import Any

QTY, CLOSE_DAY_2, CLOSE_DAY_3, CLOSE_DAY_4 = 100, 1_000, 0, 900
# 4.4: a close of 0 is read as no price, so day 3 is valued at the stale price, day 2's close.
mark_day_3 = CLOSE_DAY_3 if CLOSE_DAY_3 > 0 else CLOSE_DAY_2
bars_a = min(1, (CLOSE_DAY_3 <= 0) + (0 <= 0))  # one bar, though two of its prices are 0
bars_b = min(1, (-100 <= 0) + (-100 <= 0))  # one bar: its open and its low are -1.00


def row(part: str, fact: str, value: Any) -> dict[str, Any]:
    return {"part": part, "fact": fact, "value": value}


ROWS = (
    row("a", "no_price_dataset", "bars"),
    row("a", "no_price_cause", "price_zero"),
    row("a", "no_price_count", bars_a),
    row("a", "warnings_E30", 1),
    row("a", "first_screen_data_line_part", f"prices not positive {bars_a}"),
    row("a", "first_screen_rows_dropped", "rows dropped 0"),
    row("a", "day_3_holding_value_minor", QTY * mark_day_3),
    row("a", "day_3_value_from_the_bar_wrong", QTY * CLOSE_DAY_3),
    row("a", "day_3_close_sell", "blocked(close_not_positive)"),
    row("a", "day_4_close_sell_fill_qty", QTY),
    row("a", "day_4_close_sell_proceeds_minor", QTY * CLOSE_DAY_4),
    row("b", "no_price_cause", "price_negative"),
    row("b", "no_price_count", bars_b),
    row("b", "day_3_open_order", "blocked(no_open)"),
    row("b", "run_stopped", False),
    row("b", "at_verify_full", "V002 refuses before the run"),
)

if __name__ == "__main__":
    print(*map("{0[part]} {0[fact]:<32} {0[value]}".format, ROWS), sep="\n")
