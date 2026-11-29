"""The accounting cases against the engine (spec 8.2, 5.6.9): the NAV and P&L bridge."""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path

import numpy as np
import pytest
import yaml

from nexusbt.accounting import AccountState, FxView, Marks, bridge, value

pytestmark = pytest.mark.golden

CASES = Path(__file__).parent / "cases"
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def close_us(session: str) -> int:
    """The XKRX close of `session`, 15:30 in Seoul, as UTC microseconds."""
    at = dt.datetime.fromisoformat(f"{session}T06:30:00+00:00")
    return (at - EPOCH) // dt.timedelta(microseconds=1)


def test_G48_appreciation_without_trades() -> None:  # noqa: N802 - plan T3.3's name
    case = yaml.safe_load((CASES / "G-48.yaml").read_text(encoding="utf-8"))
    given, (expected,) = case["input"], case["expected"]
    state = dataclasses.replace(
        AccountState.start(1, given["cash_minor"]), qty=np.array([given["holding"]["qty"]])
    )
    closes = given["closes"]
    marks = Marks(np.zeros(len(closes), np.int32), np.array([float(c["close"]) for c in closes]),
                  np.array([close_us(c["session"]) for c in closes]), minor_unit=0)  # fmt: skip
    before, after = (value(state, marks, FxView(), asof=EPOCH + dt.timedelta(microseconds=at))
                     for at in marks.ts_available.tolist())  # fmt: skip
    rows = bridge(before, after, [])
    got = dataclasses.asdict(rows) | {
        "session": closes[1]["session"],
        "nav_before_minor": before.nav_economic,
        "nav_minor": after.nav_economic,
        "bridge_sum": rows.total,
        "bridge_minus_nav_change": rows.total - (after.nav_economic - before.nav_economic),
    }
    assert got.pop("fx") == 0  # of the base-currency aggregation: not a column of the case
    assert got == expected
    print(f"G-48 {got['session']}: bridge {rows.total} = NAV change, difference 0")
