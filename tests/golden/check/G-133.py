"""G-133 by arithmetic only (spec 8.2, 5.6.1): a lot size that is not given.

Run it: `uv run python tests/golden/check/G-133.py` prints one line per part. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from typing import Any

TARGET_VALUE, PRICE, MARKET = 57_000, 1_000, "KR"


def row(part: str, own: int | None, pack: int | None) -> dict[str, Any]:
    """5.6.1: the instrument's lot, else its market pack's; none, or a lot of 0, is E13."""
    lot = own if own is not None else pack
    if lot is None or lot == 0:
        return {"part": part, "lot": lot, "shares": None, "error": "E13", "assumptions": None}
    shares = lot * (TARGET_VALUE // PRICE // lot)  # floor_lot(x) = lot x floor(x / lot)
    said = f"lot {lot} from the {MARKET} pack (1 instruments)" if own is None else None
    return {"part": part, "lot": lot, "shares": shares, "error": None, "assumptions": said}


ROWS = (row("a", None, 1), row("b", 10, 1), row("c", None, None), row("d", 0, 1))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
