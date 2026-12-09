"""G-82 by arithmetic only (spec 8.2, 5.5.2): `group_caps`.

Run it: `uv run python tests/golden/check/G-82.py` prints, per part and name, its group, its
multiplier m, its weight and the count of names without a classification. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

CAP = Fraction(1, 2)
W = Fraction(1, 4)  # the four names' weight before the rule
G_X = 3 * W  # sector X holds three of them: 0.75
M_X = CAP / G_X if G_X > CAP else Fraction(1)  # m = max / G_g when over the cap (5.5.2)
G_D = W  # the fourth name alone in its group (Y, or <unknown>)
M_D = CAP / G_D if G_D > CAP else Fraction(1)
CASH = 1 - 3 * W * M_X - W * M_D  # the cut share is cash, not redistributed


def row(
    part: str,
    instrument: str,
    group: str | None,
    m: Fraction | None,
    weight: Fraction,
    unknown: int,
) -> dict[str, Any]:
    return {"part": part, "instrument": instrument, "group": group,
            "m": None if m is None else round(float(m), 6),
            "weight": round(float(weight), 6), "unknown_count": unknown}  # fmt: skip


def part(name: str, group_d: str, unknown: int) -> tuple[dict[str, Any], ...]:
    return (
        row(name, "A", "X", M_X, W * M_X, unknown),
        row(name, "B", "X", M_X, W * M_X, unknown),
        row(name, "C", "X", M_X, W * M_X, unknown),
        row(name, "D", group_d, M_D, W * M_D, unknown),
        row(name, "cash", None, None, CASH, unknown),
    )


ROWS = (*part("a", "Y", 0), *part("b", "<unknown>", 1))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
