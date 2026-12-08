"""G-136 by arithmetic only (spec 8.2, 5.7): two listings of one issuer.

Run it: `uv run python tests/golden/check/G-136.py` prints the counts and the line
`selected names sharing an issuer: median 2 · max 3 (of 20)`. No loops, classes or engine
imports (`tests/golden/test_handcalc_self.py`): X is the only issuer held by more than one
selected name, so the names sharing an issuer are the names on X, written out per decision.
"""

from statistics import median
from typing import Any

SIZE = 20
# The names on issuer X at each decision; the other names each have an issuer of their own.
ON_X_1, ON_X_2, ON_X_3 = 0, 2, 3  # none; A and B; A, B and C
# 5.7: a name counts when its issuer is that of another selected name, so X counts only when
# two or more names are on it; one name alone on X would share with no one.
c1 = ON_X_1 if ON_X_1 >= 2 else 0
c2 = ON_X_2 if ON_X_2 >= 2 else 0
c3 = ON_X_3 if ON_X_3 >= 2 else 0
# Names are counted: at decision 2 one pair and one shared issuer, but two names.
pairs_2, issuers_2 = ON_X_2 * (ON_X_2 - 1) // 2, 1
assert c2 not in (pairs_2, issuers_2)
selected_3 = SIZE  # nothing is blocked: the count changes no selection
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
    row(3, "selected", selected_3),
    row("all", "line", line),
    row("all", "line_without_issuer_id", None),  # left out
)

if __name__ == "__main__":
    print(*map("{0[decision]} {0[metric]:<22} {0[value]}".format, ROWS), sep="\n")
