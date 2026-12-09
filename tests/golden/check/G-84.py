"""G-84 by arithmetic only (spec 8.2, 5.5.2a): the drawdown brake's round trip.

Run it: `uv run python tests/golden/check/G-84.py` prints a table with, per decision, the NAV,
the shadow index, the drawdown of each, the brake's state and the multiplier m. No loops (the
table is printed with `map`), classes or engine imports (`tests/golden/test_handcalc_self.py`).
Exact fractions, rounded to 6 decimals only when written.
"""

from fractions import Fraction
from typing import Any

OFF, ON = Fraction(20, 100), Fraction(10, 100)  # brake at DD >= off; back at DDs <= on
NAV = tuple(map(Fraction, (100, 110, 95, 85, 85, 85)))  # in cash from the fourth decision on
SHADOW = tuple(map(Fraction, (100, 110, 95, 85, 92, 100)))  # 8.2's, zero costs
START = {"braked": False, "peak_after": Fraction(0), "s_peak": Fraction(0)}


def step(prev: dict[str, Any], nav: Fraction, shadow: Fraction) -> dict[str, Any]:
    """One decision: DD = 1 - V/P, DDs = 1 - S/max S; brake at DD >= off, back at DDs <= on."""
    peak = max(prev["peak_after"], nav)  # P_d: the highest NAV up to this decision
    s_peak = max(prev["s_peak"], shadow)
    dd, dds = 1 - nav / peak, 1 - shadow / s_peak
    recovered = prev["braked"] and dds <= ON  # braked: only the shadow can end it
    tripped = (not prev["braked"]) and dd >= OFF  # normal: only the NAV drawdown can start it
    braked = tripped or (prev["braked"] and not recovered)
    return {"braked": braked, "peak_after": nav if recovered else peak, "s_peak": s_peak,
            "nav": nav, "shadow": shadow, "peak": peak, "dd": dd, "dds": dds,
            "m": 0 if braked else 1, "missing": 0, "applied_at": None}  # fmt: skip


def six(x: Fraction | None) -> float | None:
    """`x` as a float rounded to 6 decimals; None stays None (a value the spec does not give)."""
    return None if x is None else round(float(x), 6)


def row(part: str, decision: int, s: dict[str, Any]) -> dict[str, Any]:
    return {"part": part, "decision": decision,
            "nav": six(s["nav"]), "shadow": six(s["shadow"]),
            "peak": six(s["peak"]), "dd": six(s["dd"]),
            "dds": six(s["dds"]), "state": "braked" if s["braked"] else "normal",
            "m": s["m"], "peak_after": six(s["peak_after"]),
            "missing_count": s["missing"], "applied_at": s["applied_at"]}  # fmt: skip


D1 = step(START, NAV[0], SHADOW[0])
D2 = step(D1, NAV[1], SHADOW[1])
D3 = step(D2, NAV[2], SHADOW[2])
D4 = step(D3, NAV[3], SHADOW[3])
D5 = step(D4, NAV[4], SHADOW[4])
D6 = step(D5, NAV[5], SHADOW[5])
assert (D4["m"], D5["m"], D6["m"]) == (0, 0, 1)  # two decisions at m = 0: one round trip
# (b) C holds 0.5 of the shadow and is delisted with a terminal return of -1, the other 0.5 is
# flat: the shadow's return is 0.5 x (-1) + 0.5 x 0, so S5 = 85 x 0.5, not the 92 a missing
# value read as 0 would give.
S5_B = SHADOW[3] * (1 + Fraction(1, 2) * -1 + Fraction(1, 2) * 0)
assert Fraction(85, 2) == S5_B
D5_B = step(D4, NAV[4], S5_B)
# (b, late) the terminal value is not known at the fifth decision: 0 and one missing value
# counted there, applied at the first decision after the disclosure, the sixth. 8.2 gives no
# shadow value for it, so the shadow and DDs are left empty; the NAV side is unchanged.
D5_LATE = {**D5, "shadow": None, "dds": None, "missing": 1, "applied_at": 6}

ROWS = (
    row("a", 1, D1), row("a", 2, D2), row("a", 3, D3), row("a", 4, D4), row("a", 5, D5),
    row("a", 6, D6), row("b", 5, D5_B), row("b_late", 5, D5_LATE),
)  # fmt: skip
HEADER = "part    dec      NAV   shadow     peak       DD      DDs  state    m  missing"


def cell(x: float | None, spec: str) -> str:
    """`x` written by `spec`, or a dash right-aligned in the same 8 columns when it is None."""
    return f"{'-':>8}" if x is None else format(x, spec)


def line(r: dict[str, Any]) -> str:
    return (f"{r['part']:<7} {r['decision']:>3} {cell(r['nav'], '>8.2f')} "
            f"{cell(r['shadow'], '>8.2f')} {cell(r['peak'], '>8.2f')} {cell(r['dd'], '>8.6f')} "
            f"{cell(r['dds'], '>8.6f')}  {r['state']:<7} {r['m']:>2}  "
            f"{r['missing_count']:>6}")  # fmt: skip


if __name__ == "__main__":
    print(HEADER, *map(line, ROWS), sep="\n")
