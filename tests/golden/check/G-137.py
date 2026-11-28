"""G-137 by arithmetic only (spec 8.2, 3.9): a small value never prints as 0.0%.

Run it: `uv run python tests/golden/check/G-137.py` prints one line per value. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact decimals, so 0.05% is
compared as written.
"""

from decimal import Decimal
from typing import Any

SMALL = Decimal("0.05")  # in percent: under it, one decimal would read 0.0%
MINUS = chr(0x2212)  # the minus sign 3.9 writes, not the hyphen-minus of the keyboard


def printed(value: str) -> str:
    """3.9: one decimal; two significant digits when not 0 and under 0.05% in size."""
    percent = Decimal(value) * 100
    size = abs(percent)
    sign = MINUS if percent < 0 else ""
    if percent == 0 or size >= SMALL:
        return f"{sign}{size:.1f}%"
    places = 1 - size.adjusted()  # adjusted(): the exponent of the first significant digit
    return f"{sign}{size:.{places}f}%"


def row(value: str) -> dict[str, Any]:
    return {"stored": float(value), "printed": printed(value)}


ROWS = (row("0.094"), row("0.00004"), row("-0.0003"), row("0"))

if __name__ == "__main__":
    print(*map("{0[stored]!s:>8} -> {0[printed]}".format, ROWS), sep="\n")
