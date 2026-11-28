"""G-138 by arithmetic only (spec 8.2, 5.6.10): a pending order rebased at a split.

Run it: `uv run python tests/golden/check/G-138.py` prints one line per part. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integer division only.
"""

from typing import Any


def rebased(part: str, requested: int, num: int, den: int) -> dict[str, Any]:
    """5.6.10 `order_rebased` for an order with nothing filled or cancelled yet, lot 1."""
    new_requested = requested * num // den
    new_filled = 0 * num // den
    new_remaining = requested * num // den  # remaining = requested before the rebase; lot 1
    new_cancelled = new_requested - new_filled - new_remaining
    assert new_cancelled >= 0
    assert new_requested == new_filled + new_cancelled + new_remaining  # INV-18
    gone = new_remaining == 0  # the rebase dropped the whole quantity
    return {"part": part, "requested_qty": new_requested, "filled_qty": new_filled,
            "cancelled_qty": new_cancelled, "remaining_qty": new_remaining,
            "status": "CANCELLED" if gone else None,  # 8.2 names the status of (c) only
            "reason": "split_fraction" if gone else None,
            "open_fill_qty": new_remaining}  # fmt: skip


ROWS = (rebased("a", 10, 1, 3), rebased("b", 7, 1, 3), rebased("c", 9, 1, 100))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
