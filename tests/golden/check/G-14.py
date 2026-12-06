"""G-14 by arithmetic only (spec 8.2): a halt carries the order over, and it expires at 20.

Run it: `uv run python tests/golden/check/G-14.py` prints the order's state per session through
the halt and its expiry after 20 sessions. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`).
"""

from operator import itemgetter
from typing import Any

REQUESTED = 100  # shares, a rebalance market buy at=open, tif=gtc, made at session 0's decision
MAX_AGE = 20  # [execution] max_order_age_sessions, the default (3.11 table, 5.6.2)
LAST_HALTED = 20  # obs_status = halted in sessions 1 to 20; session 21 trades again

COLUMNS = ("session", "event", "end", "age_sessions", "filled_qty", "cancelled_qty",
           "remaining_qty", "status")  # fmt: skip


def halted(session: int) -> dict[str, Any]:
    """A halted session before the last: blocked, 0 filled, all carried over (5.6.5).

    The order is made after session 0's close_mark (5.6.3 phase order) with age 0, and each
    later close_mark adds 1, halted or not (5.6.2, 5.6.3 (6)): its age after session n is n.
    """
    assert session < MAX_AGE, "below the maximum age the order is still alive"
    return {"session": session, "event": "blocked(halted)", "end": None, "age_sessions": session,
            "filled_qty": 0, "cancelled_qty": 0, "remaining_qty": REQUESTED,
            "status": "ACCEPTED"}  # fmt: skip


# Session 20: the session's block is recorded first, then the expiry at close_mark (5.6.2 "Why
# an order did not fill"); an expired order moves its remaining quantity to cancelled.
assert LAST_HALTED == MAX_AGE, "the age reaches the maximum in a halted session"
expired = {"session": MAX_AGE, "event": "blocked(halted)", "end": "EXPIRED(max_age)",
           "age_sessions": MAX_AGE, "filled_qty": 0, "cancelled_qty": REQUESTED,
           "remaining_qty": 0, "status": "EXPIRED"}  # fmt: skip

ROWS = (
    {"session": 0, "event": None, "end": None, "age_sessions": 0, "filled_qty": 0,
     "cancelled_qty": 0, "remaining_qty": REQUESTED, "status": "NEW"},
    halted(1), halted(2), halted(3), halted(4), halted(5), halted(6), halted(7), halted(8),
    halted(9), halted(10), halted(11), halted(12), halted(13), halted(14), halted(15),
    halted(16), halted(17), halted(18), halted(19),
    expired,
    # Session 21 trades again at 10,100; the order has ended, so nothing fills.
    expired | {"session": LAST_HALTED + 1, "event": None, "end": None},
)  # fmt: skip


def conserved(row: dict[str, Any]) -> bool:
    """INV-18: requested = filled + cancelled + remaining."""
    total: int = row["filled_qty"] + row["cancelled_qty"] + row["remaining_qty"]
    return total == REQUESTED


assert all(map(conserved, ROWS)), "INV-18 holds in every session"


def line(row: dict[str, Any]) -> str:
    return "{!s:>7} {!s:<16} {!s:<16} {!s:>12} {!s:>10} {!s:>13} {!s:>13} {!s:<9}".format(
        *itemgetter(*COLUMNS)(row)
    )


if __name__ == "__main__":
    print(f"requested {REQUESTED}, max_age_sessions {MAX_AGE}, halted sessions 1 to {LAST_HALTED}")
    print(line(dict(zip(COLUMNS, COLUMNS, strict=True))))
    print("\n".join(map(line, ROWS)))
