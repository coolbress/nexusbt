"""The accounting cases against the engine (spec 8.2, 5.6.9): the NAV and P&L bridge."""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path

import numpy as np
import pytest
import yaml

from nexusbt.accounting import AccountState, FxView, Marks, bridge, value
from nexusbt.accounting._ratios import cash_in_lieu, convert, event_ratio
from nexusbt.accounting._shares import floor_lot
from nexusbt.accounting._state import round_minor
from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy

pytestmark = pytest.mark.golden

CASES = Path(__file__).parent / "cases"
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def close_us(session: str) -> int:
    """The XKRX close of `session`, 15:30 in Seoul, as UTC microseconds."""
    at = dt.datetime.fromisoformat(f"{session}T06:30:00+00:00")
    return (at - EPOCH) // dt.timedelta(microseconds=1)


def test_G53_exact_share_arithmetic() -> None:  # noqa: N802 - plan T3.9's name
    """G-53, every row: the ratio used, the holding and the fraction after, the fraction's
    cash where the row gives a previous close, and what the run does otherwise. (d) is the
    target share count. The exclusion of (k)'s instrument is the snapshot's open (4.4-4);
    here the event gives no ratio and names the cause."""
    case = yaml.safe_load((CASES / "G-53.yaml").read_text(encoding="utf-8"))
    blank = dict.fromkeys(("policy", "ratio", "shares", "fraction", "cash_in_lieu_minor",
                           "outcome", "wrong"))  # fmt: skip
    for row in case["expected"]:
        given = case["input"][row["part"]]
        got = blank | {"part": row["part"], "policy": row["policy"], "wrong": row["wrong"]}
        if "weight" in given:  # (d)
            shares = given["weight"] * given["decision_value"] / given["price"]
            got["shares"] = floor_lot(np.array([shares]), np.array([given["lot"]])).item()
            assert (got, int(shares)) == (row, row["wrong"])
            continue
        policy = DecimalRatioPolicy(row["policy"] or "exclude_instrument")
        columns = (given["ratio_num"], given["ratio_den"], given.get("share_factor"))
        if row["outcome"] == "E13":
            with pytest.raises(AccountingDataError) as raised:
                event_ratio(row["part"], *columns, policy)
            assert (got | {"outcome": raised.value.code}) == row
            continue
        used = event_ratio(row["part"], *columns, policy)
        if used.ratio is None:
            assert (got | {"outcome": f"excluded {used.cause}"}) == row
            continue
        shares, fraction = convert(given["qty"], used.ratio)
        got |= {"ratio": f"{used.ratio.numerator}/{used.ratio.denominator}", "shares": shares,
                "fraction": round(float(fraction), 6),
                "outcome": "E30 ratio_decimal_literal" if used.literal else None}  # fmt: skip
        if "prev_close" in given:
            paid = cash_in_lieu(given["qty"], fraction, used.ratio, given["prev_close"], 0)
            got["cash_in_lieu_minor"] = round_minor(np.array([paid])).item()
        elif fraction:  # 8.2 gives no previous close to price it with (#914 Decisions, 3)
            got["cash_in_lieu_minor"] = "no price given"
        assert got == row
        assert shares != row["wrong"]
    assert len(case["expected"]) == 13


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
