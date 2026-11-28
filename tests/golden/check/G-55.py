"""G-55 by arithmetic only (spec 8.2, 5.6.13): a distribution right before a delisting.

Run it: `uv run python tests/golden/check/G-55.py` prints one row per part. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions, amounts in cents, each
amount rounded once.
"""

from fractions import Fraction
from typing import Any

REF, DIST = Fraction(1513), Fraction(1510)  # ref_price and the distribution a share, cents


def ref_star(ref_units: Fraction, dist: Fraction) -> Fraction:
    """5.6.13: `ref*` = `ref_units` x the price factor of the cash distribution."""
    return ref_units * (1 - dist / ref_units)


def row(
    part: str, dist: Fraction, terminal: Fraction, outcome: str | None = None
) -> dict[str, Any]:
    return {"part": part, "distribution_minor": round(dist), "terminal_minor": round(terminal),
            "total_minor": round(dist) + round(terminal), "outcome": outcome}  # fmt: skip


booked = 10 * DIST  # booked at the ex-date, once
policy = 10 * ref_star(REF, DIST) * (1 + 0)  # basis (c) of 5.6.13: the policy's 0
inclusive = 10 * REF * (1 + 0) - booked  # basis (a): the booked distribution is subtracted
exclusive = 10 * REF * (1 + Fraction("-0.998017"))  # basis (b): no distribution factor
# (e) a 2:1 split before the distribution: 20 shares, ref_units halved, 7.55 a share.
split_units = REF / 2
split_terminal = 20 * ref_star(split_units, Fraction(755))
# (f) a short of 10 under basis (a): every sign turns.
short = -10 * REF * (1 + 0) - (-booked)
# (g) one share of (b): the label's terminal term, and its return from an entry at 15.13.
one_share = DIST + (REF - DIST)
assert one_share / REF - 1 == 0
# (h) inclusion unknown: long takes (a)'s reading, short (b)'s, the side with less value.
h_short = -10 * REF * (1 + 0)

ROWS = (
    row("a", booked, policy),
    row("b", booked, inclusive),
    row("c", booked, inclusive),  # the flag learned later erases nothing already booked
    row("d", booked, exclusive),
    row("e", 20 * Fraction(755), split_terminal),
    row("f", -booked, short),
    row("g", DIST, REF - DIST, "R = 0"),
    # (g) on the other parts' data, one share entered at 15.13 (5.8, 5.6.13's shared function).
    row("g on a", DIST, 1 * ref_star(REF, DIST), "R = 0"),
    row("g on c", DIST, 1 * REF * (1 + 0) - DIST, "R = 0"),
    row("g on e", 2 * Fraction(755), 2 * ref_star(split_units, Fraction(755)), "R = 0"),
    row("g on f", DIST, 1 * REF * (1 + 0) - DIST, "R = 0"),  # the label is one share, long
    row("h long", booked, inclusive, "E30"),
    row("h short", -booked, h_short, "E30"),
    {"part": "h error", "distribution_minor": None, "terminal_minor": None,
     "total_minor": None, "outcome": "E13"},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
