"""G-135 by arithmetic only (spec 8.2, 5.7): delisted in the period, zero included.

Run it: `uv run python tests/golden/check/G-135.py` prints one line per part. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from typing import Any

UNIVERSE = 412  # u: the instruments the universe held at any decision of the run


def row(part: str, delisted: int) -> dict[str, Any]:
    """3.9 headline rule 11: the count is always on the `data` line, with no threshold."""
    return {"part": part, "d": delisted, "u": UNIVERSE,
            "data_line_part": f"delisted {delisted} of {UNIVERSE} in the period"}  # fmt: skip


# (a) 7 delisted in the period; (b) an empty `delistings` and no `delisted_on`: 0 + 0.
ROWS = (row("a", 7), row("b", 0 + 0))

if __name__ == "__main__":
    print(*map("{0[part]} {0[data_line_part]}".format, ROWS), sep="\n")
