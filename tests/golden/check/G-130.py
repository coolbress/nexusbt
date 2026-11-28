"""G-130 by arithmetic only (spec 8.2, 5.6.11): a dividend amount of zero, or none.

Run it: `uv run python tests/golden/check/G-130.py` prints one row per part and moment. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Amounts in cents.
"""

from decimal import Decimal
from typing import Any

QTY = 100


def row(part: str, moment: str, per_share: str | None, *, terms_known: bool) -> dict[str, Any]:
    """5.6.11: q x D once the amount is known; unknown amount is an entitlement left out of
    `decision_value`; no amount where the terms are said to be known is E13."""
    if per_share is None and terms_known:
        return {"part": part, "moment": moment, "entitled_qty": None, "amount_minor": None,
                "booked": None, "in_decision_value": None, "error": "E13"}  # fmt: skip
    if per_share is None:
        return {"part": part, "moment": moment, "entitled_qty": QTY, "amount_minor": None,
                "booked": "entitlement_of_unknown_amount", "in_decision_value": False,
                "error": None}  # fmt: skip
    return {"part": part, "moment": moment, "entitled_qty": QTY,
            "amount_minor": int(QTY * Decimal(per_share) * 100), "booked": "receivable",
            "in_decision_value": True, "error": None}  # fmt: skip


ROWS = (
    row("a", "ex_date", "0.0", terms_known=True),
    row("b", "ex_date", None, terms_known=False),
    row("b", "first_session_after_terms", "0.50", terms_known=True),
    row("c", "before_the_run", None, terms_known=True),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
