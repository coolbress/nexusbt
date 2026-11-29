"""The accounting cases against the engine (spec 8.2, 5.6.9): the NAV and P&L bridge."""

from __future__ import annotations

import dataclasses
import datetime as dt
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from nexusbt.accounting import AccountState, FxView, Marks, bridge, value
from nexusbt.accounting._actions import convert_holding, unlock
from nexusbt.accounting._ratios import cash_in_lieu, convert, event_ratio
from nexusbt.accounting._shares import floor_lot
from nexusbt.accounting._state import position_values, round_minor
from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy, Phase, SessionInputs
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side, Status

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


def nav(state: AccountState, closes: dict[str, float], session: str) -> int:
    """`nav_economic` of a one-instrument sleeve in won at the close of `session`."""
    days = [d for d in closes if d <= session]
    marks = Marks(np.zeros(len(days), np.int32), np.array([float(closes[d]) for d in days]),
                  np.array([close_us(d) for d in days]), minor_unit=0)  # fmt: skip
    at = EPOCH + dt.timedelta(microseconds=close_us(session))
    return value(state, marks, FxView(), asof=at).nav_economic


def test_G17() -> None:  # noqa: N802 - plan T3.9's name
    """G-17, every row: 105 shares across a 1-for-10 reverse split, the half share paid at
    the previous raw close in new-share terms. The event is applied to the state as
    `session_start` (a) will; the loop reads the resolver with a later pull request."""
    case = yaml.safe_load((CASES / "G-17.yaml").read_text(encoding="utf-8"))
    given, (event,) = case["settings"], case["corporate_actions"]
    closes = {b["session_date"]: b["close"] for b in case["bars"]["bars_1d"]}
    before, effective = closes
    held = given["holding"]
    shares, cost = np.array([held["qty"]]), np.array([float(held["avg_cost"])])
    state = dataclasses.replace(AccountState.start(1, given["cash_minor"]), qty=shares,
                                sellable_qty=shares, avg_cost=cost)  # fmt: skip
    ratio = event_ratio(
        event["event_id"],
        event["ratio_num"],
        event["ratio_den"],
        event["share_factor"],
        DecimalRatioPolicy.EXCLUDE_INSTRUMENT,
    ).ratio
    assert ratio is not None
    assert (given["state_at_close_of"], event["ex_date"], ratio) == (
        before, effective, Fraction(1, 10))  # fmt: skip
    after, change = convert_holding(state, 0, ratio, closes[before], 0, session=1)
    seen = {(before, "close_mark"): (state, None, nav(state, closes, before)),
            (effective, "session_start"): (after, change.cash_in_lieu_minor, None),
            (effective, "close_mark"): (after, None, nav(after, closes, effective))}  # fmt: skip
    for row in case["expected"]:
        at, paid, worth = seen.pop((row["session"], row["phase"]))
        assert row == {"session": row["session"], "phase": row["phase"], "qty": int(at.qty[0]),
                       "avg_cost": at.avg_cost[0], "cash_in_lieu_minor": paid,
                       "cash_minor": at.cash_minor, "nav_minor": worth}  # fmt: skip
    assert not seen


def test_G18() -> None:  # noqa: N802 - plan T3.9's name
    """G-18, every row: 10 new stock-dividend shares valued from the ex-date and sellable from
    the pay date's session. Sessions are counted from 2020-01-03 over the weekdays."""
    case = yaml.safe_load((CASES / "G-18.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    event, qty = given["event"], given["holding"]["qty"]
    closes = {c["session"]: c["close"] for c in given["closes"]}
    first = dt.date.fromisoformat(given["holding_at_close_of"])
    days = [str(first + dt.timedelta(days=n)) for n in (0, 3, 4, 5, 6)]
    assert (given["bonus_shares_tradable"], set(closes) < set(days)) == ("at_pay_date", True)
    state = dataclasses.replace(AccountState.start(1, given["cash_minor"]), qty=np.array([qty]),
                                sellable_qty=np.array([qty]))  # fmt: skip
    ratio = Fraction(event["ratio_num"], event["ratio_den"])
    rows, paid = [], days.index(event["pay_date"])
    for n, day in enumerate(days):
        state = unlock(state, n)  # `session_start`
        if day == event["ex_date"]:
            state, _ = convert_holding(state, 0, ratio, closes[days[n - 1]], 0, session=n,
                                       locked_until_session=paid)  # fmt: skip
        if day in closes:
            held, free = int(state.qty[0]), int(state.sellable_qty[0])
            worth = nav(state, closes, day)
            rows.append({"session": day, "qty": held, "sellable_qty": free,
                         "locked_qty": held - free, "nav_minor": worth})  # fmt: skip
    assert rows == case["expected"]
    assert len(rows) == 4


def pending(state: AccountState, requested: int) -> AccountState:
    """`state` with a market buy at the open, `NEW` and due in session 1."""
    return o.add(state, instrument_idx=0, side=Side.BUY, requested_qty=requested,
                 decision_price=1000.0, eligible_from_session=1)  # fmt: skip


def open_fills(state: AccountState, price: float, minor_unit: int = 0) -> int:
    """What session 1's open fills for the one instrument at `price`, lot 1, no cost."""
    bar = np.array([price])
    inputs = SessionInputs(1, bar, bar, bar, np.ones(1, np.int64), minor_unit)
    result = step_session(state, None, inputs, SimConfig())
    return sum(e.qty for p, e in result.events if p is Phase.OPEN and e.kind == "fill")


QTY = ("requested", "filled", "cancelled", "remaining")


def test_G138_pending_order_rebase_rounding() -> None:  # noqa: N802 - plan T3.9's name
    """G-138, every row, rebased at the start of the session and filled at its open (1,000
    won, cash enough). The cells the case leaves null, by #914 Decisions 5 and 6: (a) and (b)
    keep their status, `NEW`, and their `order_rebased` carries no reason."""
    case = yaml.safe_load((CASES / "G-138.yaml").read_text(encoding="utf-8"))
    for row in case["expected"]:
        given = case["input"][row["part"]]
        assert given["filled_qty"] == given["cancelled_qty"] == 0
        start = pending(AccountState.start(1, 10_000_000), given["requested_qty"])
        ratio = Fraction(given["ratio"]["num"], given["ratio"]["den"])
        state, events = o.rebase(start, 0, ratio, 1)
        status, last = Status(int(state.order_status[0])), events[-1]
        got: dict[str, object] = {f"{k}_qty": int(getattr(state, f"order_{k}_qty")[0]) for k in QTY}
        got |= {"part": row["part"], "status": status.name if row["status"] else None,
                "reason": last.reason if row["reason"] else None,
                "open_fill_qty": open_fills(state, 1000.0)}  # fmt: skip
        assert got == row
        if row["status"] is None:
            assert (status, [e.reason for e in events]) == (Status.NEW, [None])
    assert len(case["expected"]) == 3


def test_G122_reverse_splits_and_a_pending_order() -> None:  # noqa: N802 - plan T3.9's name
    """G-122, every row, in cents: two holdings converted and a pending buy rebased to
    nothing, which then has nothing to fill at the open."""
    case = yaml.safe_load((CASES / "G-122.yaml").read_text(encoding="utf-8"))
    a, b, c = (case["input"][k] for k in "abc")

    def converted(part: dict[str, Any], cash: int) -> tuple[AccountState, AccountState, Any]:
        shares = np.array([part["holding"]["qty"]])
        held = dataclasses.replace(AccountState.start(1, cash), qty=shares, sellable_qty=shares)
        ratio = Fraction(part["ratio"]["num"], part["ratio"]["den"])
        return held, *convert_holding(held, 0, ratio, part["holding"]["prev_close"], 2, session=1)

    def cents(s: AccountState, price: float) -> int:
        return s.cash_minor + int(position_values(s.qty, np.array([price]), 2).sum())

    held, after, change = converted(a, a["cash_minor"])
    got: dict[tuple[str, str], object] = {
        ("a", "qty_after"): int(after.qty[0]),
        ("a", "cash_in_lieu_minor"): change.cash_in_lieu_minor,
        ("a", "nav_before_minor"): cents(held, a["holding"]["prev_close"]),
        ("a", "nav_after_minor"): cents(after, a["close_after"])}  # fmt: skip
    _, after, change = converted(b, 0)
    got |= {("b", "qty_after"): int(after.qty[0]), ("b", "fraction"): float(change.fraction),
            ("b", "cash_in_lieu_minor"): change.cash_in_lieu_minor}  # fmt: skip
    order = c["order"]
    assert (order["side"], order["type"], order["at"]) == ("buy", "market", "open")
    ratio = Fraction(c["ratio"]["num"], c["ratio"]["den"])
    start = pending(AccountState.start(1, 1_000_000), order["requested_qty"])
    state, _ = o.rebase(start, 0, ratio, order["lot"])
    status = Status(int(state.order_status[0])).name
    got |= {("c", "remaining_qty"): int(state.order_remaining_qty[0]), ("c", "status"): status,
            ("c", "status_not"): "FILLED" if status != "FILLED" else None,
            ("c", "open_fills"): open_fills(state, 1.0, 2)}  # fmt: skip
    assert {(r["part"], r["metric"]): r["value"] for r in case["expected"]} == got


def test_G16() -> None:  # noqa: N802 - plan T3.9's name
    """G-16's six rows of the holding and the pending buy (#914 Decisions, 7): the two rows of
    the exit order need a stop order, which is T3.6's and T3.7's, and are not read here."""
    case = yaml.safe_load((CASES / "G-16.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    held, buy, event = given["holding"], given["pending_order"], given["event"]
    assert (buy["side"], buy["type"], buy["filled_qty"] + buy["cancelled_qty"]) == (
        "buy",
        "market",
        0,
    )
    state = dataclasses.replace(AccountState.start(1, 0), qty=np.array([held["qty"]]),
                                sellable_qty=np.array([held["sellable_qty"]]),
                                avg_cost=np.array([float(held["avg_cost"])]))  # fmt: skip
    before = pending(state, buy["requested_qty"])
    ratio = Fraction(event["ratio_num"], event["ratio_den"])
    after, change = convert_holding(before, 0, ratio, given["prev_close_raw"], 0, session=1)
    after, _ = o.rebase(after, 0, ratio, given["lot_size"])

    def read(s: AccountState) -> dict[str, object]:
        orders = {f"pending_{k}_qty": int(getattr(s, f"order_{k}_qty")[0]) for k in QTY}
        return {"holding_qty": int(s.qty[0]), "avg_cost": s.avg_cost[0], **orders}

    seen = {k: (read(before)[k], read(after)[k]) for k in read(before)}
    seen["cash_in_lieu_minor"] = (None, change.cash_in_lieu_minor)
    rows = {r["item"]: (r["before"], r["after"]) for r in case["expected"]}
    assert set(rows) - set(seen) == {"exit_remaining_qty", "exit_stop_price"}
    assert {k: rows[k] for k in rows if k in seen} == {k: v for k, v in seen.items() if k in rows}
    assert (len(rows), len(set(rows) & set(seen))) == (8, 6)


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
