"""G-136 by arithmetic only (spec 8.2, 5.7): two listings of one issuer.

Run it: `uv run python tests/golden/check/G-136.py` prints the counts and the line
`selected names sharing an issuer: median 2 · max 3 (of 20)`. No loops, classes or engine
imports (`tests/golden/test_handcalc_self.py`): each decision's issuers are a list, and the
names sharing one are those whose issuer is not seen exactly once.
"""

from collections import Counter
from statistics import median
from typing import Any

SIZE = 20


def others(first: int) -> list[str]:
    """Distinct issuers I<first> .. I20, one per remaining name."""
    return list(map("I{:02d}".format, range(first, SIZE + 1)))


def sharing(issuers: list[str]) -> int:
    """5.7: the selected names whose issuer is that of another selected name."""
    return len(issuers) - list(Counter(issuers).values()).count(1)


D1 = others(1)  # 20 issuers, each once
D2 = ["X", "X", *others(3)]  # A and B: X
D3 = ["X", "X", "X", *others(4)]  # A, B and C: X
assert len(D1) == len(D2) == len(D3) == SIZE
c1, c2, c3 = sharing(D1), sharing(D2), sharing(D3)
# Names are counted: at decision 2 one pair and one shared issuer, but two names.
assert c2 == 2
line = (
    "selected names sharing an issuer: "
    f"median {median([c1, c2, c3]):g} · max {max(c1, c2, c3)} (of {SIZE})"
)


def row(decision: Any, metric: str, value: Any) -> dict[str, Any]:
    return {"decision": decision, "metric": metric, "value": value}


ROWS = (
    row(1, "sharing_an_issuer", c1),
    row(2, "sharing_an_issuer", c2),
    row(3, "sharing_an_issuer", c3),
    row(3, "selected", len(D3)),  # nothing is blocked
    row("all", "line", line),
    row("all", "line_without_issuer_id", None),  # left out
)

if __name__ == "__main__":
    print(*map("{0[decision]} {0[metric]:<22} {0[value]}".format, ROWS), sep="\n")
