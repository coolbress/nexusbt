"""5.6.8 and 4.7: the statutory charges a run reads, the verified `tax` and `other` rows of the
cost table on the block's cells (#841, ADR 0057; #1085 Decisions, 5). Rows written by hand."""

from __future__ import annotations

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.config.packs import load_pack
from nexusbt.contracts import STATUTORY
from nexusbt.data._statutory import statutory_bps

pytestmark = pytest.mark.unit
DAYS = np.array(["2020-06-30", "2020-07-01", "2021-01-04"], "datetime64[D]")
IDS = ("KR:A", "KR:B", "KR:C")
#: A on KOSPI, B on KOSDAQ, C with a venue the groups table does not name.
VENUES = pa.table({"instrument_id": list(IDS), "venue_mic": ["XKRX", "XKOS", "XXXX"]})


def row(market: str, side: str, component: str, bps: float, since: str, until: str,
        verified: bool = True, country: str = "KR") -> dict[str, str]:  # fmt: skip
    return {"country": country, "market": market, "side": side, "component": component,
            "bps": str(bps), "min_amount": "0", "valid_from": since, "valid_to": until,
            "source": "-", "verified": "true" if verified else "false"}  # fmt: skip


def test_verified_rows_on_their_cells() -> None:
    rows = [
        row("KOSPI", "sell", "tax", 23, "2020-01-01", "2020-07-01"),  # ends before 2020-07-01
        row("KOSPI", "sell", "tax", 18, "2020-07-01", ""),  # no end
        row("*", "sell", "other", 0.5, "2020-01-01", ""),  # every group, C's none included
        row("KOSDAQ", "sell", "tax", 99, "2020-01-01", "", verified=False),  # not read
        row("KOSDAQ", "buy", "commission", 1.5, "2020-01-01", ""),  # not a statutory row
        row("*", "sell", "tax", 7, "2020-01-01", "", country="US"),  # another market's
    ]
    got = statutory_bps(VENUES, IDS, DAYS, "KR", load_pack("KR"), rows)
    assert got is not None
    assert got.shape == (3, 3, len(STATUTORY))
    sell_tax, sell_other = STATUTORY.index(("sell", "tax")), STATUTORY.index(("sell", "other"))
    assert got[:, :, sell_tax].tolist() == [[23, 0, 0], [18, 0, 0], [18, 0, 0]]
    assert got[:, :, sell_other].tolist() == [[0.5] * 3] * 3
    assert not got[:, :, :sell_tax].any()  # no buy row


def test_no_verified_row_reads_none() -> None:
    """The shipped table holds no verified row (0 of 48): nothing to read, in either market."""
    for market in ("KR", "US"):
        assert statutory_bps(VENUES, IDS, DAYS, market, load_pack(market)) is None
    late = [row("*", "sell", "tax", 18, "2022-01-01", "")]  # verified, after the run
    assert statutory_bps(VENUES, IDS, DAYS, "KR", load_pack("KR"), late) is None
    # A pack without a venue table (`_generic`) is not asked for one when no row is read.
    assert statutory_bps(None, IDS, DAYS, "JP", load_pack("_generic")) is None
