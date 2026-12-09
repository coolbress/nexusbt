"""The accounting cases against the engine (spec 8.2, 5.6.9): the NAV and P&L bridge."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import shutil
import sqlite3
import warnings
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

import nexusbt as nx
import nexusbt.accounting._marks as mk
import nexusbt.contracts as c
import nexusbt.execution as execution
import nexusbt.execution._loop as loop
from nexusbt.accounting import AccountState, BridgeRows, FxView, Marks, bridge, bridge_of, value
from nexusbt.accounting._actions import convert_holding, due_events, unlock
from nexusbt.accounting._delistings import TERMINAL_CASH
from nexusbt.accounting._dividends import paid_before_ex
from nexusbt.accounting._journal import KINDS
from nexusbt.accounting._journal import lines as journal_lines
from nexusbt.accounting._marks import micros
from nexusbt.accounting._ratios import cash_in_lieu, convert, event_ratio
from nexusbt.accounting._shares import floor_lot
from nexusbt.accounting._state import position_values, round_minor
from nexusbt.api import Run
from nexusbt.api._record import rights_lapsed
from nexusbt.config.packs import load_pack
from nexusbt.contracts import (
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    DecimalRatioPolicy,
    DelistingPolicy,
    ExecutionAtPolicy,
    OrderTypePolicy,
    Phase,
    ResolvedActions,
    SessionInputs,
)
from nexusbt.data import DataConfig, open_snapshot, pay_before_ex_lines, unvalued_lines
from nexusbt.data._actions import declared_pay_dates, with_declared_pay_dates
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._feed import Feed
from nexusbt.execution._orders import Side, Status
from nexusbt.execution._simulate import weights
from nexusbt.execution._sizing import target_shares
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.actions import resolve
from nexusbt_tds.hash import write_hashes
from nexusbt_tds.manifest import Manifest
from uncapped import UNCAPPED, uncapped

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
    result = step_session(state, inputs, SimConfig())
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


def actions_at(rows: list[dict[str, Any]], ts_open: dt.datetime) -> ActionsAt:
    """The resolver over `rows` at a session's start: the engine resolves nothing itself."""
    keys = dict.fromkeys(k for r in rows for k in r)  # every column, not the first row's alone
    table = pa.Table.from_pylist([dict.fromkeys(keys) | r for r in rows])
    return ActionsAt(ts_open, ResolvedActions(resolve(table, ts_open).chains))


def test_G45_split_ratio_revised() -> None:  # noqa: N802 - plan T3.9's name
    """G-45, every row, through the session loop: the decision of 2020-01-03 buys 30, and at
    the start of 2020-01-06 the resolver's amended version, 3-for-1, makes the holding 300 and
    the order 90, which fills at that open. Sessions open at 09:00 in Seoul, 00:00 UTC."""
    case = yaml.safe_load((CASES / "G-45.yaml").read_text(encoding="utf-8"))
    given, placed = case["settings"], case["settings"]["execution"]
    ts = ("ts_effective", "ts_announced", "ts_terms_available")
    rows = [r | {k: dt.datetime.fromisoformat(r[k]) for k in ts} for r in case["corporate_actions"]]
    config = SimConfig(at=ExecutionAtPolicy(placed["at"]), tif=placed["tif"],
                       order_type=OrderTypePolicy(placed["order"]))  # fmt: skip
    shares = np.array([given["holding"]["qty"]])
    state = dataclasses.replace(AccountState.start(1, given["cash_minor"]), qty=shares,
                                sellable_qty=shares)  # fmt: skip
    weights = {t["decision"]: t["weight"] for t in case["input"]["targets"]}
    seen, last = {}, None
    before = actions_at(rows, dt.datetime(2020, 1, 2, tzinfo=dt.UTC))  # the session before the run
    for n, bar in enumerate(case["bars"], start=1):
        day, price = bar["session_date"], np.array([float(bar["open"])])
        now = actions_at(rows, dt.datetime.fromisoformat(f"{day}T00:00:00+00:00"))
        weight = np.array([weights[day]]) if day in weights else None
        inputs = SessionInputs(n, price, np.array([float(bar["close"])]), price,
                               np.array([given["lot_size"]]), 0, weight, actions=now,
                               before=before, instruments=(bar["instrument_id"],),
                               prev_mark=last)  # fmt: skip
        result = step_session(state, inputs, config)
        for phase in Phase:
            filled = sum(e.qty for p, e in result.events if p is phase and e.kind == "fill")
            seen[day, phase.name.lower()] = (result.after[phase], filled, result.value_minor)
        state, before, last = result.state, now, np.array([float(bar["close"])])
    for row in case["expected"][:4]:
        at, filled, worth = seen[row["session"], row["phase"]]
        valued = worth if row["value_minor"] is not None else None
        assert row == {"session": row["session"], "phase": row["phase"], "qty": int(at.qty[0]),
                       "order_requested_qty": int(at.order_requested_qty[0]),
                       "order_remaining_qty": int(at.order_remaining_qty[0]),
                       "fill_qty": filled or None, "cash_minor": at.cash_minor,
                       "value_minor": valued}  # fmt: skip
    wrong = {r["metric"]: r["value"] for r in case["expected"][4:]}
    after_start = seen["2020-01-06", "session_start"][0]
    assert wrong == {"qty_by_first_version_wrong": 200, "order_by_first_version_wrong": 60}
    assert (int(after_start.qty[0]), int(after_start.order_requested_qty[0])) != (200, 60)


def test_G34() -> None:  # noqa: N802 - plan T3.9's name
    """G-34, every row, through the session loop: (a) a bonus issue's 50 new shares valued and
    not sellable before the pay date; (b) a paid capital reduction, 80 shares and 100,000 won a
    receivable from the effective session, cash at the pay date (#914 Decisions, 8). Sessions
    are positions in a weekday calendar from 2020-01-02 and open at 00:00 UTC."""
    case = yaml.safe_load((CASES / "G-34.yaml").read_text(encoding="utf-8"))
    calendar = tuple(dt.date(2020, 1, d) for d in (2, 3, 6, 7, 8, 9))
    rows = []
    for part in "ab":
        given = case["input"][part]
        event = given["event"] | {"event_id": part, "instrument_id": "X", "revision_of": None}
        event["ts_effective"] = dt.datetime(2020, 1, 6, tzinfo=dt.UTC)  # its session's open
        event["pay_date"] = dt.date.fromisoformat(event["pay_date"])
        for k in ("ts_announced", "ts_terms_available"):
            event[k] = dt.datetime.fromisoformat(event[k])
        shares = np.array([given["holding"]["qty"]])
        state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
        before, last = actions_at([event], dt.datetime(2020, 1, 2, tzinfo=dt.UTC)), None
        for close in given["closes"]:
            day = dt.date.fromisoformat(close["session"])
            now = actions_at([event], dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC))
            price = np.array([float(close["close"])])
            inputs = SessionInputs(calendar.index(day), price, price, price, np.ones(1, np.int64),
                                   0, actions=now, before=before, instruments=("X",),
                                   prev_mark=last, calendar=calendar)  # fmt: skip
            result = step_session(state, inputs, SimConfig())
            state, before, last = result.state, now, price
            owed, worth = int(state.receivable_amount_minor.sum()), result.value_minor
            rows.append({"part": part, "session": close["session"], "qty": int(state.qty[0]),
                         "sellable_qty": int(state.sellable_qty[0]), "receivable_minor": owed,
                         "cash_minor": state.cash_minor, "nav_minor": worth})  # fmt: skip
    assert rows == case["expected"]


def test_G46_split_and_dividend_same_day() -> None:  # noqa: N802 - plan T3.9's name
    """G-46's holding: the 2-for-1 split makes 200 shares at the ex-date's start (#914 Decisions,
    8). The cash dividend beside it is the resolver's other chain, left to T3.10a (#915), which
    reads the case's receivable, cash and NAV columns. US sessions open at 14:30 UTC."""
    case = yaml.safe_load((CASES / "G-46.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    split, dividend = given["events"]
    opens = {d: dt.datetime.fromisoformat(f"{d}T14:30:00+00:00")
             for d in (given["holding_at_close_of"], split["ex_date"])}  # fmt: skip
    known = dt.datetime(2024, 2, 20, tzinfo=dt.UTC)
    rows = [{"event_id": f"G46-{n}", "instrument_id": "US:T00001", "kind": e["kind"],
             "ts_effective": opens[e["ex_date"]], "ts_announced": known,
             "ts_terms_available": known, "ratio_num": e.get("ratio_num"),
             "ratio_den": e.get("ratio_den"), "cash_per_share": e.get("cash_per_share"),
             "status": "effective", "revision_of": None}
            for n, e in enumerate(given["events"])]  # fmt: skip
    day_before, ex = given["holding_at_close_of"], split["ex_date"]
    now, before = actions_at(rows, opens[ex]), actions_at(rows, opens[day_before])
    shares = np.array([given["holding"]["qty"]])
    state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    found, others = due_events(now, before, ("US:T00001",), state.qty,
                               DecimalRatioPolicy.EXCLUDE_INSTRUMENT)  # fmt: skip
    assert dividend["kind"] == "cash_dividend"
    assert ([d.ratio for d in found], others) == ([Fraction(2)], [("G46-1", "cash_dividend")])
    after, _ = convert_holding(state, 0, found[0].ratio, 50.00, 2, session=1)
    read = {r["session"]: r["qty"] for r in case["expected"] if "session" in r}
    assert (read[day_before], read[ex]) == (int(state.qty[0]), int(after.qty[0]))


def paying(eid: str, cash: float | None, ex: str, pay: str) -> dict[str, Any]:
    """A cash dividend of X going ex at the open of `ex` (00:00 UTC), its amount known well
    before: the TDS row the dividend cases leave to the implementing ticket."""
    known = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)
    return {"event_id": eid, "instrument_id": "X", "kind": "cash_dividend",
            "ts_effective": dt.datetime.fromisoformat(f"{ex}T00:00:00+00:00"),
            "ts_announced": known, "ts_terms_available": known, "cash_per_share": cash,
            "pay_date": dt.date.fromisoformat(pay), "status": "effective",
            "revision_of": None}  # fmt: skip


def run_sessions(state: AccountState, rows: list[dict[str, Any]], closes: dict[str, float],
                 minor_unit: int = 0, calendar: tuple[str, ...] = (),
                 config: SimConfig | None = None,
                 ) -> dict[str, tuple[AccountState, int]]:  # fmt: skip
    """The sessions of `closes` through the loop: each one's state and value at its end. The
    calendar is `calendar`, or those sessions, with the one before the run in front."""
    days = tuple(map(dt.date.fromisoformat, calendar or closes))
    opens = [dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in days]
    before, seen = actions_at(rows, opens[0] - dt.timedelta(days=1)), {}
    whole = actions_at(rows, dt.datetime.max.replace(tzinfo=dt.UTC)).actions
    for day, close in closes.items():
        n, bar = days.index(dt.date.fromisoformat(day)), np.array([float(close)])
        now = actions_at(rows, opens[n])
        inputs = SessionInputs(n, bar, bar, bar, np.ones(1, np.int64), minor_unit, actions=now,
                               before=before, instruments=("X",), prev_mark=bar,
                               calendar=days, after_the_fact=whole)  # fmt: skip
        result = step_session(state, inputs, config or SimConfig())
        state, before = result.state, now
        seen[day] = (state, result.value_minor)
    return seen


def shares(qty: int, cash_minor: int = 0) -> AccountState:
    held = np.array([qty])
    return dataclasses.replace(AccountState.start(1, cash_minor), qty=held, sellable_qty=held)


def owed(state: AccountState) -> int:
    return int(state.receivable_amount_minor.sum())


def lines_of(state: AccountState, day: str, calendar: tuple[str, ...]) -> BridgeRows:
    """The bridge lines of `day`'s session start, as a saved run reads them from its rows."""
    n = calendar.index(day)
    rows = [(KINDS[k], a, u) for k, a, u, s in zip(
        state.journal_kind.tolist(), state.journal_amount_minor.tolist(),
        state.journal_amount_unrounded.tolist(), state.journal_session.tolist(),
        strict=True) if s == n]  # fmt: skip
    return bridge_of(0, rows)


def test_G19() -> None:  # noqa: N802 - plan T3.10a's name
    """G-19, every row, through the session loop: the receivable of 50,000 won from the
    ex-date's start is not cash before the pay date's, and the NAV does not move."""
    case = yaml.safe_load((CASES / "G-19.yaml").read_text(encoding="utf-8"))
    given, event = case["input"], case["input"]["event"]
    rows = [paying("G19", event["cash_per_share"], event["ex_date"], event["pay_date"])]
    closes = {c["session"]: c["close"] for c in given["closes"]}
    week = tuple(f"2020-01-{d}" for d in ("03", "06", "07", "08", "09"))
    seen = run_sessions(shares(given["holding"]["qty"]), rows, closes, calendar=week)
    got = [{"session": day, "qty": int(s.qty[0]), "receivable_minor": owed(s),
            "cash_minor": s.cash_minor, "nav_minor": worth}
           for day, (s, worth) in seen.items()]  # fmt: skip
    assert (got, len(got)) == (case["expected"], 4)


def test_G21() -> None:  # noqa: N802 - plan T3.10's name
    """G-21, every row: the row without a `pay_date` takes the date the package declares, with
    `pay_date_status = declared`, and the session loop pays it at the first session on or
    after it: at once on the ex-date, or on Monday for a Saturday."""
    case = yaml.safe_load((CASES / "G-21.yaml").read_text(encoding="utf-8"))
    given, event = case["input"], case["input"]["event"]
    days = ("2024-03-29", "2024-04-01", "2024-04-02", "2024-04-03", "2024-04-04", "2024-04-05",
            "2024-04-08")  # fmt: skip
    closes = dict.fromkeys(days, 9_500.0) | {c["session"]: c["close"] for c in given["closes"]}
    got = []
    for part, declared in given["declarations"].items():
        row = paying(f"G21{part}", event["cash_per_share"], event["ex_date"], event["ex_date"])
        row |= {"pay_date": None, "pay_date_status": None,
                "ex_date": dt.date.fromisoformat(event["ex_date"])}  # fmt: skip
        table = declared_pay_dates(pa.Table.from_pylist([row]), declared["pay_date_when_missing"],
                                   "G-21")  # fmt: skip
        (written,) = table.to_pylist()
        seen = run_sessions(shares(given["holding"]["qty"], given["cash_minor"]), [written],
                            closes, calendar=days)  # fmt: skip
        wanted = [r["session"] for r in case["expected"] if r["part"] == part]
        got += [{"part": part, "session": day, "pay_date": written["pay_date"].isoformat(),
                 "pay_date_status": written["pay_date_status"], "receivable_minor": owed(s),
                 "cash_minor": s.cash_minor, "nav_minor": worth}
                for day, (s, worth) in seen.items() if day in wanted]  # fmt: skip
    assert got == case["expected"]


def test_G111_pay_date_before_the_ex_date() -> None:  # noqa: N802 - the case's name
    """G-111, every row: a pay date before the ex-date is paid at the ex-date's start, on the
    holding of the close before, counted once as `pay_before_ex` with its one E30; the shares
    bought at the ex-date's open earn nothing."""
    case = yaml.safe_load((CASES / "G-111.yaml").read_text(encoding="utf-8"))
    given, event, buy = case["input"], case["input"]["event"], case["input"]["buy"]
    closes = {c["session"]: c["close"] for c in given["closes"]}
    days = tuple(map(dt.date.fromisoformat, closes))
    row = paying("G111", event["cash_per_share"], event["ex_date"], event["pay_date"])
    start = shares(given["holding"]["qty"], given["cash_minor"])
    start = o.add(
        start,
        instrument_idx=0,
        side=Side.BUY,
        requested_qty=buy["qty"],
        decision_price=closes[buy["decision_session"]],
        eligible_from_session=days.index(dt.date.fromisoformat(buy["fill_session"])),
    )
    got = []
    for day, (s, worth) in run_sessions(start, [row], closes).items():
        booked = len(s.booked_qty) > 0
        pay = dt.date(1970, 1, 1) + dt.timedelta(days=int(s.booked_pay_date[0])) if booked else None
        used = max(pay, days[int(s.booked_ex_session[0])]) if pay else None  # 5.6.11's rule
        counted = paid_before_ex(s, days) if booked else None
        got.append(
            {
                "session": day,
                "qty": int(s.qty[0]),
                "dividend_minor": int(s.booked_amount_minor.sum()),
                "receivable_minor": owed(s),
                "cash_minor": s.cash_minor,
                "nav_minor": worth,
                "pay_date_used": used and used.isoformat(),
                "pay_before_ex": counted,
                "e30": None if counted is None else len(pay_before_ex_lines(counted)),
            }
        )
    assert got == case["expected"]


def test_a_declaration_of_neither_form_is_E14() -> None:  # noqa: N802 - the error's code
    """TDS 5.11 gives two forms; anything else stops rather than guess a date."""
    row = paying("D", 500.0, "2024-04-01", "2024-04-01") | {
        "pay_date": None,
        "ex_date": dt.date(2024, 4, 1),
    }
    for wrong in ({"rule": "pay_date"}, {"calendar_days": -1}, {"calendar_days": 2.5},
                  {"calendar_days": True}, {"rule": "ex_date", "calendar_days": 5},
                  {"calendar_days": 3_000_000}):  # fmt: skip  # the last: past the year 9999
        with pytest.raises(c.SnapshotError, match="not a declaration the engine reads"):
            declared_pay_dates(pa.Table.from_pylist([row]), wrong, "s")
    # Analysis is not blocked on the pay date (5.6.11): its reads leave the rows as they are.
    manifest = Manifest(Path("."), {"snapshot_id": "s", "datasets": [
        {"name": "corporate_actions", "kind": "corporate_actions",
         "params": {"pay_date_when_missing": {"rule": "pay_date"}}}]})  # fmt: skip
    table = pa.Table.from_pylist([row])
    assert with_declared_pay_dates(manifest, table, analysis=True) is table
    with pytest.raises(c.SnapshotError, match="not a declaration the engine reads"):
        with_declared_pay_dates(manifest, table)
    # A row that has its date keeps it, as its status.
    dated = paying("E", 500.0, "2024-04-01", "2024-04-05") | {
        "pay_date_status": "observed",
        "ex_date": dt.date(2024, 4, 1),
    }
    (kept,) = declared_pay_dates(pa.Table.from_pylist([dated]), {"rule": "ex_date"},
                                 "s").to_pylist()  # fmt: skip
    assert (kept["pay_date"], kept["pay_date_status"]) == (dt.date(2024, 4, 5), "observed")
    # A package that leaves the optional `pay_date_status` column out gets it, as `declared`.
    bare = {k: v for k, v in row.items() if k != "pay_date_status"}
    (filled,) = declared_pay_dates(pa.Table.from_pylist([bare]), {"calendar_days": 4},
                                   "s").to_pylist()  # fmt: skip
    assert (filled["pay_date"], filled["pay_date_status"]) == (dt.date(2024, 4, 5), "declared")
    # A `pay_date_status` column all null, written with no type, gets its type and the status.
    untyped = pa.Table.from_pylist([row | {"pay_date_status": None}])
    assert pa.types.is_null(untyped.schema.field("pay_date_status").type)
    (typed,) = declared_pay_dates(untyped, {"rule": "ex_date"}, "s").to_pylist()
    assert (typed["pay_date"], typed["pay_date_status"]) == (dt.date(2024, 4, 1), "declared")


def g120(part: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """G-120's input of `part` and its expected values by metric."""
    case = yaml.safe_load((CASES / "G-120.yaml").read_text(encoding="utf-8"))
    rows = {r["metric"]: r["value"] for r in case["expected"] if r["part"] == part}
    return case["input"][part], rows


def test_G120_dividend_rounded_once() -> None:  # noqa: N802 - plan T3.10a's name
    """G-120 (c): 3 shares at 0.4 won are one entry of 1 won. The value before rounding has
    no row (#945, place 12) and is not read."""
    given, expected = g120("c")
    rows = [paying("G120c", given["cash_per_share"], "2020-01-06", "2020-01-08")]
    closes = {"2020-01-06": 1000.0, "2020-01-07": 1000.0}
    state = run_sessions(shares(given["shares"]), rows, closes)["2020-01-06"][0]
    per_share = round_minor(np.array([given["cash_per_share"]])).item()
    assert {"entries": len(state.receivable_amount_minor), "amount_minor": owed(state),
            "per_share_rounding_wrong": given["shares"] * per_share} == expected  # fmt: skip


def test_G120_receivable_to_cash_leaves_nav() -> None:  # noqa: N802 - plan T3.10a's name
    """G-120 (d): the receivable of 5,000.00 is cash at the start of t; the NAV is the same
    to the cent. The dividend that makes it is this test's: 50.00 on each of the 100."""
    given, expected = g120("d")
    qty, close = given["holding"]["qty"], given["holding"]["close"]
    each = given["receivable_minor"] / 100 / qty
    rows = [paying("G120d", each, "2016-02-16", "2016-02-18")]
    closes = dict.fromkeys(("2016-02-16", "2016-02-17", "2016-02-18"), close)
    seen = run_sessions(shares(qty, given["cash_minor"]), rows, closes, minor_unit=2)
    (before, was), (after, worth) = seen["2016-02-17"], seen["2016-02-18"]
    assert owed(before) == given["receivable_minor"]
    assert {"nav_before_minor": was, "cash_at_t_minor": after.cash_minor,
            "receivable_at_t_minor": owed(after), "nav_at_t_minor": worth} == expected  # fmt: skip


def test_G35() -> None:  # noqa: N802 - plan T3.10's name
    """G-35, every row, through the session loop: a return of capital and a dividend paid net
    are not withheld; the gross dividend's 7,700 won is its own `taxes` row on the ex-date, and
    the payment moves no line."""
    case = yaml.safe_load((CASES / "G-35.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    week = ("2024-03-29", "2024-04-01", "2024-04-02", "2024-04-03", "2024-04-04", "2024-04-05")
    taxed = SimConfig(withholding=given["withholding"])
    got = []
    for part, event in given["events"].items():
        row = paying(f"G35{part}", event["cash_per_share"], event["ex_date"], event["pay_date"])
        row |= {"kind": event["kind"], "gross_or_net": event["gross_or_net"]}
        closes = dict.fromkeys(week[1:], 10_000.0)
        seen = run_sessions(shares(given["holding"]["qty"]), [row], closes, calendar=week,
                            config=taxed)  # fmt: skip
        for day in (event["ex_date"], event["pay_date"]):
            s, lines = seen[day][0], lines_of(seen[day][0], day, week)
            got.append({"part": part, "session": day, "distributions_minor": lines.distributions,
                        "taxes_minor": lines.taxes, "receivable_minor": owed(s),
                        "cash_minor": s.cash_minor})  # fmt: skip
    assert got == case["expected"]


def test_withholding_with_a_tax_in_part_of_a_won_stops() -> None:
    """#1083 Decision 2: at 502 won, 100 x 502 x 0.154 is 7,730.8 won, which the KR pack
    rounds down and the loop half up; the E18 stays until T3.23 (#1088) applies the pack."""
    row = paying("W", 502.0, "2024-04-01", "2024-04-05")
    taxed = SimConfig(withholding={"KR": 0.154})
    with pytest.raises(CapabilityError, match="withholding other than 0 is not built yet"):
        run_sessions(shares(100), [row], {"2024-04-01": 10_000.0},
                     calendar=("2024-03-29", "2024-04-01", "2024-04-05"), config=taxed)  # fmt: skip


def weekdays(first: str, last: str, *holidays: str) -> tuple[str, ...]:
    """The sessions from `first` to `last`: every weekday but `holidays`."""
    start, end = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    days = (start + dt.timedelta(n) for n in range((end - start).days + 1))
    return tuple(d.isoformat() for d in days if d.weekday() < 5 and d.isoformat() not in holidays)


def revised(case: dict[str, Any], eid: str) -> list[dict[str, Any]]:
    """The case's `versions` as the TDS rows of one chain: the first known well before its
    ex-date, each later one from its `known` instant, terms and all."""
    rows = []
    for n, v in enumerate(case["input"]["versions"]):
        row = paying(f"{eid}-{n}", v["cash_per_share"], v["ex_date"], v["pay_date"])
        row |= {"status": v["status"], "revision_of": f"{eid}-0" if n else None}
        if n:
            known = dt.datetime.fromisoformat(v["known"])
            row |= {"ts_announced": known, "ts_terms_available": known}
        rows.append(row)
    return rows


def corrected(name: str, days: tuple[str, ...]) -> None:
    """A G-43 or G-44 case through the session loop, every row: the receivable, the cash, the
    day's `distributions` and `action_corrections`, and the NAV."""
    case = yaml.safe_load((CASES / f"{name}.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    closes = dict.fromkeys(days, 9_500.0) | {c["session"]: c["close"] for c in given["closes"]}
    seen = run_sessions(shares(given["holding"]["qty"], given["cash_minor"]),
                        revised(case, name), closes, calendar=days)  # fmt: skip
    got = []
    for row in case["expected"]:
        s, worth = seen[row["session"]]
        lines = lines_of(s, row["session"], days)
        got.append({"session": row["session"], "receivable_minor": owed(s),
                    "cash_minor": s.cash_minor, "distributions_minor": lines.distributions,
                    "action_corrections_minor": lines.action_corrections,
                    "nav_minor": worth})  # fmt: skip
    assert got == case["expected"]
    assert int(seen[days[-1]][0].booked_qty[0]) == given["holding"]["qty"]  # the ex-date's


def test_G43_dividend_revised_after_payment() -> None:  # noqa: N802 - plan T3.10's name
    """G-43: 450 won a share known on the holiday of 05-01, after the payment of 500: one cash
    correction of -5,000 at the start of 05-02, the April rows as they were."""
    corrected("G-43", weekdays("2024-03-29", "2024-05-03", "2024-05-01"))


def test_G44_dividend_cancelled() -> None:  # noqa: N802 - plan T3.10's name
    """G-44: cancelled on the evening of 04-12, before the pay date 04-26: the receivable is
    reversed at the start of 04-15, and nothing is paid on 04-26."""
    corrected("G-44", weekdays("2024-03-29", "2024-04-26"))


def test_G130_amount_of_zero_is_a_zero_receivable() -> None:  # noqa: N802 - plan T3.10a's name
    """G-130 (a): `cash_per_share` 0.0 books a receivable of 0 cents, and no error."""
    case = yaml.safe_load((CASES / "G-130.yaml").read_text(encoding="utf-8"))
    given, (row,) = case["input"], [r for r in case["expected"] if r["part"] == "a"]
    rows = [paying("G130a", given["a"]["cash_per_share"], "2020-01-06", "2020-01-09")]
    closes = {"2020-01-06": 10.0, "2020-01-09": 10.0}
    seen = run_sessions(shares(given["entitled_qty"]), rows, closes, minor_unit=2)
    state, worth = seen["2020-01-06"]
    assert len(state.receivable_amount_minor) == 1
    assert row == {"part": "a", "moment": "ex_date", "entitled_qty": int(state.qty[0]),
                   "amount_minor": owed(state), "booked": "receivable",
                   "in_decision_value": worth == int(state.qty[0]) * 1000 + owed(state),
                   "error": None}  # fmt: skip
    assert seen["2020-01-09"][0].receivable_amount_minor.tolist() == []  # paid, as any other


def g20(series: str, state: AccountState, rows_wanted: list[str]) -> None:
    """G-20's rows of `series`, through the session loop from `state`: `nav_decision` is the
    loop's value, `nav_economic` the valuation's, with the amount after the fact."""
    case = yaml.safe_load((CASES / "G-20.yaml").read_text(encoding="utf-8"))
    given, event = case["input"], case["input"]["event"]
    row = paying("G20", event["cash_per_share"], event["ex_date"], event["pay_date"])
    row |= {k: dt.datetime.fromisoformat(event[k]) for k in ("ts_announced", "ts_terms_available")}
    days = [f"2020-01-{d:02}" for d in (3, 6, 7, 8, 9, 10, 13, 14, 15)]
    closes = dict.fromkeys(days, float(given["closes"][1]["close"]))
    closes[days[0]] = float(given["closes"][0]["close"])
    seen = run_sessions(state, [row], closes)
    got = [{"series": series, "session": day, "qty": int(s.qty[0]), "receivable_minor": owed(s),
            "cash_minor": s.cash_minor, "nav_decision_minor": worth,
            "nav_economic_minor": nav(s, closes, day)}
           for day, (s, worth) in seen.items() if day in rows_wanted]  # fmt: skip
    assert got == [r for r in case["expected"] if r["series"] == series]
    held = [seen[day][0] for day in ("2020-01-06", "2020-01-10", "2020-01-13")]
    assert [s.entitlement_qty.tolist() for s in held] == [[100], [100], []]


def test_G20() -> None:  # noqa: N802 - plan T3.10a's name
    """G-20, the base series: an entitlement of unknown amount, out of `nav_decision` and in
    `nav_economic`, a receivable from the first session after the publication."""
    g20("base", shares(100), [f"2020-01-{d}" for d in ("03", "06", "10", "13", "15")])


def test_G20_entitlement_survives_exit_before_terms() -> None:  # noqa: N802 - plan's name
    """G-20, the variant: the 100 shares sold at the 01-07 open, before the amount is public;
    the entitlement on 100 stays."""
    sold = o.add(shares(100), instrument_idx=0, side=Side.SELL, requested_qty=100,
                 decision_price=9500.0, eligible_from_session=2)  # fmt: skip
    g20("variant", sold, ["2020-01-10", "2020-01-13", "2020-01-15"])


def test_G130_amount_given_later() -> None:  # noqa: N802 - plan T3.10a's name
    """G-130 (b): a null amount with null terms is not yet published; the later version's
    0.50 makes a receivable of 50.00 at the first session after its terms time."""
    case = yaml.safe_load((CASES / "G-130.yaml").read_text(encoding="utf-8"))
    given, part = case["input"], case["input"]["b"]
    first = paying("G130b", None, "2020-01-06", "2020-01-09")
    first |= {"ts_terms_available": part["first_version"]["ts_terms_available"]}
    later = first | {"event_id": "G130b2", "revision_of": "G130b", "ts_announced": None,
                     "cash_per_share": part["later_version"]["cash_per_share"],
                     "ts_terms_available": dt.datetime(2020, 1, 6, 9, tzinfo=dt.UTC)}  # fmt: skip
    closes = {"2020-01-06": 10.0, "2020-01-07": 10.0}
    seen = run_sessions(shares(given["entitled_qty"]), [first, later], closes, minor_unit=2)
    got = []
    for moment, day in (("ex_date", "2020-01-06"), ("first_session_after_terms", "2020-01-07")):
        state, worth = seen[day]
        waiting = state.entitlement_qty.tolist()
        got.append({"part": "b", "moment": moment, "error": None,
                    "entitled_qty": waiting[0] if waiting else int(state.qty[0]),
                    "amount_minor": None if waiting else owed(state),
                    "booked": "entitlement_of_unknown_amount" if waiting else "receivable",
                    "in_decision_value": worth != int(state.qty[0]) * 1000})  # fmt: skip
    assert got == [r for r in case["expected"] if r["part"] == "b"]
    assert seen["2020-01-06"][0].entitlement_amount_minor.tolist() == [5_000]  # after the fact


def with_dividend(source: Path, at: Path, **columns: object) -> Path:
    """A copy of `source` with `columns` set on KR:T00001's dividend, rehashed."""
    shutil.copytree(source, at)
    data = json.loads((at / "tds.json").read_text(encoding="utf-8"))
    (files,) = [d["files"] for d in data["datasets"] if d["name"] == "corporate_actions"]
    for f in files:
        table = pq.read_table(part := at / f["path"])
        rows = [r | columns if r["instrument_id"] == "KR:T00001" else r
                for r in table.to_pylist()]  # fmt: skip
        pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), part)
        f.update(bytes=part.stat().st_size, rows=len(rows))
    (at / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(at)
    return at


def test_G130_amount_missing_with_terms_time_E13(tmp_path: Path) -> None:  # noqa: N802
    """G-130 (c), at the open: a null amount on a row whose `ts_terms_available` is given is
    E13 naming the event; with that time null too the package opens, and so it does where the
    row is cancelled. The package is the synthetic generator's with two dividends."""
    case = yaml.safe_load((CASES / "G-130.yaml").read_text(encoding="utf-8"))
    (row,) = [r for r in case["expected"] if r["part"] == "c"]
    dividends = [{"dataset": "corporate_actions", "instrument_id": i, "kind": "cash_dividend",
                  "ex_date": "2020-01-07", "cash_per_share": 1.0}
                 for i in ("KR:T00001", "US:T00001")]  # fmt: skip
    source = make_snapshot(tmp_path / "paid", preset="tiny", events=dividends)
    terms = dt.datetime(2020, 1, 3, tzinfo=dt.UTC)
    missing = with_dividend(source, tmp_path / "c", cash_per_share=None, ts_terms_available=terms)
    with pytest.raises(AccountingDataError) as raised:
        open_snapshot(DataConfig(path=missing))
    assert raised.value.parts["what"] == (
        "dividend KR:E000001 has ts_terms_available but no cash_per_share")  # fmt: skip
    assert raised.value.parts["fix"] == "ask the producer for the amount"
    assert (row["moment"], raised.value.code) == ("before_the_run", row["error"])
    unpublished = with_dividend(source, tmp_path / "b", cash_per_share=None,
                                ts_terms_available=None)  # fmt: skip
    cancelled = with_dividend(source, tmp_path / "x", cash_per_share=None,
                              ts_terms_available=terms, status="cancelled")  # fmt: skip
    for opened in (source, unpublished, cancelled):
        assert open_snapshot(DataConfig(path=opened)).id == "synth-0001"


def test_G46_dividend_on_the_evening_holding() -> None:  # noqa: N802 - G-46's rows
    """G-46, every row, through the session loop: the dividend of 1.00 is the 100 shares' of
    the evening before, 100.00, not 200.00 on the 200 the split makes (#914 Decisions, 8)."""
    case = yaml.safe_load((CASES / "G-46.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    split, dividend = given["events"]
    row = paying("G46-1", dividend["cash_per_share"], dividend["ex_date"], dividend["pay_date"])
    halved = row | {"event_id": "G46-0", "kind": "split", "cash_per_share": None,
                    "pay_date": None, "ratio_num": split["ratio_num"],
                    "ratio_den": split["ratio_den"]}  # fmt: skip
    closes = {c["session"]: c["close"] for c in given["closes"]}
    seen = run_sessions(shares(given["holding"]["qty"]), [halved, row], closes, minor_unit=2)
    got = [{"session": day, "qty": int(s.qty[0]), "receivable_minor": owed(s),
            "cash_minor": s.cash_minor, "nav_minor": worth}
           for day, (s, worth) in seen.items()]  # fmt: skip
    assert got == [r for r in case["expected"] if "session" in r]
    (wrong,) = [r for r in case["expected"] if "metric" in r]
    assert owed(seen[split["ex_date"]][0]) != wrong["value_minor"]


def test_G120_pay_date_on_a_weekend() -> None:  # noqa: N802 - plan T3.10a's name
    """G-120 (e): a pay date on Saturday 2016-02-20 pays at Monday's start; until then the
    receivable is in the NAV. 100 shares at 10.00 a share are this test's."""
    given, expected = g120("e")
    rows = [paying("G120e", given["amount_minor"] / 100 / 100, given["ex_date"], given["pay_date"])]
    closes = dict.fromkeys(("2016-02-16", "2016-02-17", "2016-02-18", "2016-02-19",
                            "2016-02-22"), 10.0)  # fmt: skip
    seen = run_sessions(shares(100), rows, closes, minor_unit=2)
    due = [day for day, (s, _) in seen.items() if owed(s)]
    paid = next(day for day, (s, _) in seen.items() if s.cash_minor)
    assert all(worth == 100 * 1000 + given["amount_minor"] for _, worth in seen.values())
    assert {"paid_at_start_of": paid, "receivable_from": due[0], "receivable_last_close": due[-1],
            "receivable_minor_until_paid": owed(seen[due[-1]][0]),
            "cash_change_minor": seen[paid][0].cash_minor} == expected  # fmt: skip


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
    assert got.pop("taxes") == 0  # a line the case predates (#921 Decisions, 6): no tax here
    assert got == expected
    print(f"G-48 {got['session']}: bridge {rows.total} = NAV change, difference 0")


def leaving_session(state: AccountState, n: int, days: tuple[dt.date, ...], close: float,
                    row: dict[str, Any], config: SimConfig) -> StepResult:  # fmt: skip
    """Session `n` of X in cents at `close`, no corporate action, with its delisting `row`."""
    bar = np.array([close])
    now, before = (actions_at_none(days[k]) for k in (n, n - 1))
    inputs = SessionInputs(n, bar, bar, bar, np.ones(1, np.int64), 2, actions=now,
                           before=before, instruments=("X",), calendar=days,
                           delistings=(row,))  # fmt: skip
    return step_session(state, inputs, config)


def actions_at_none(day: dt.date) -> ActionsAt:
    return ActionsAt(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC), ResolvedActions({}))


def test_G22() -> None:  # noqa: N802 - plan T3.11's name
    """G-22's eight rows, through the session loop: under every policy an observed row's
    terminal amount of 100 shares is by `ret_observed`, an estimated row's by the column
    5.6.13's table gives (#1084; T3.11a held the observed rows alone)."""
    case = yaml.safe_load((CASES / "G-22.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    days = (dt.date(2024, 3, 7), dt.date(2024, 3, 8))
    for expected in case["expected"]:
        row = given["rows"][expected["row"]] | {
            "delisting_id": "G22", "instrument_id": "X", "exit_date": days[1],
            "ref_date": days[0], "ref_price": given["ref_price"]}  # fmt: skip
        config = SimConfig(delisting_policy=DelistingPolicy(expected["policy"]))
        result = leaving_session(shares(given["qty"]), 1, days, given["ref_price"], row, config)
        # r as the account shows it: the terminal amount over q x ref, less 1
        r = round(result.state.cash_minor / (given["qty"] * given["ref_price"] * 100) - 1, 6)
        got = {"row": expected["row"], "policy": expected["policy"], "r": r + 0.0}
        # no pay date: cash at x (#916 Decisions, 5)
        assert expected == got | {"terminal_minor": result.state.cash_minor}
        assert result.state.qty.tolist() == [0]
    assert len(case["expected"]) == 8


def test_G121a_removal_at_the_terminal_session() -> None:  # noqa: N802 - plan T3.11a's name
    """G-121 (a), both rows: Thursday's close marks the holding; at Friday's start it leaves
    with no fill, and the NAV does not move. The case gives no pay date; the form of the
    amount on Friday, which the case leaves null, is not asserted."""
    case = yaml.safe_load((CASES / "G-121.yaml").read_text(encoding="utf-8"))
    given = case["input"]["a"]
    last, x = (dt.date.fromisoformat(given[k]) for k in ("last_trading_date", "exit_date"))
    days = (dt.date(2024, 3, 6), last, x)
    row = {"delisting_id": "G121a", "instrument_id": "X", "last_trading_date": last,
           "exit_date": x, "ref_date": last, "ref_price": given["ref_price"],
           "exit_value_status": "observed", "ret_observed": given["ret_observed"]}  # fmt: skip
    state, got = shares(given["holding"]["qty"]), []
    for n in (1, 2):
        result = leaving_session(state, n, days, given["ref_price"], row, SimConfig())
        state = result.state
        held = int(position_values(state.qty, np.array([given["ref_price"]]), 2).sum())
        got.append({"part": "a", "moment": f"{days[n]} close_mark", "qty": int(state.qty[0]),
                    "holding_value_minor": held, "receivable_minor": owed(state),
                    "fills": sum(e.kind == "fill" for _, e in result.events),
                    "nav_minor": result.value_minor})  # fmt: skip
    expected = [r for r in case["expected"] if r["part"] == "a"]
    assert expected[1]["receivable_minor"] is None
    got[1]["receivable_minor"] = None
    assert (got, len(got)) == (expected, 2)


def halted_session(state: AccountState, event: dict[str, Any], last: float,
                   weight: float | None = None) -> StepResult:  # fmt: skip
    """Session t, 2020-01-06, with no bar of X, its last close `last` on 2020-01-03, and
    `event` effective at t's start; in won. The loop computes the valuation price."""
    week = tuple(dt.date(2020, 1, d) for d in (3, 6, 7, 8))
    opens = [dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in week]
    known = dt.datetime(2019, 12, 20, tzinfo=dt.UTC)
    rows = [{"event_id": "G54", "instrument_id": "X", "ts_effective": opens[1],
             "ts_announced": known, "ts_terms_available": known, "status": "effective",
             "revision_of": None, "pay_date": week[3], "cash_per_share": None,
             "ratio_num": None, "ratio_den": None} | event]  # fmt: skip
    none = np.array([np.nan])
    target = None if weight is None else np.array([weight])
    friday_open = np.array([(opens[0] - EPOCH) // dt.timedelta(microseconds=1)])
    inputs = SessionInputs(1, none, none, none, np.ones(1, np.int64), 0, target,
                           np.array([2], np.int8), actions=actions_at(rows, opens[1]),
                           before=actions_at(rows, opens[0]), instruments=("X",),
                           prev_mark=np.array([last]), calendar=week, currency="KRW",
                           last_close=np.array([last]),
                           last_close_open_us=friday_open)  # fmt: skip
    return step_session(state, inputs, SimConfig())


def test_G54_stale_mark_after_action() -> None:  # noqa: N802 - plan T3.22a's name
    """G-54, every row, through the session loop; (i)'s bridge row is from the day before's
    close to the loop's values. Printed beside the v3 formula: holding x the unadjusted last
    close, plus the receivable."""
    case = yaml.safe_load((CASES / "G-54.yaml").read_text(encoding="utf-8"))
    got, wrong = [], []
    for part in ("i", "ii"):
        given = case["input"][part]
        qty, last = given["qty"], float(given["close_t_minus_1"])
        result = halted_session(shares(qty), given["event"], last)
        assert result.mark_status is not None
        held = int(position_values(result.state.qty, result.mark, 0).sum())
        row = {"part": part, "qty": int(result.state.qty[0]), "mark": result.mark[0],
               "mark_status": ("traded", "stale", "stale_adjusted")[result.mark_status[0]],
               "holding_value": held, "receivable": owed(result.state),
               "total": result.value_minor, "bridge_sum": None}  # fmt: skip
        if part == "i":
            marks = Marks(np.zeros(1, np.int32), np.array([last]),
                          np.array([close_us("2020-01-03")]), minor_unit=0)  # fmt: skip
            at = dt.datetime(2020, 1, 3, 6, 30, tzinfo=dt.UTC)
            before = value(shares(qty), marks, FxView(), asof=at)
            after = position_values(result.state.qty, result.mark, 0)
            row["bridge_sum"] = bridge(
                before, dataclasses.replace(before, position_minor=after), []
            ).total
        got.append(row)
        wrong.append(int(result.state.qty[0] * last) + owed(result.state))
        print(f"G-54 ({part}) {row['total']:,}; the v3 formula: {wrong[-1]:,}")
    # (iv): the decision of (i)'s day, on the same price.
    given, weight = case["input"]["i"], case["input"]["iv"]["target_weight"]
    start = shares(given["qty"], case["input"]["iv"]["cash"])
    result = halted_session(start, given["event"], float(given["close_t_minus_1"]), weight)
    target = target_shares(np.array([weight]), result.value_minor, result.mark,
                           np.ones(1, np.int64), 0)  # fmt: skip
    orders = result.state.order_requested_qty
    got.append({"part": "iv", "decision_value": result.value_minor, "target_qty": int(target[0]),
                "order_qty": int(orders.sum()), "orders": len(orders)})  # fmt: skip
    assert (got, wrong) == (case["expected"], [2_000, 1_100])


def test_G129_price_not_positive_keeps_the_last_mark() -> None:  # noqa: N802 - plan's name
    """G-129 (a)'s two rows of this ticket: day 3, `close` 0.00 on a traded bar, values the
    100 shares at day 2's 10.00. Its blocked sell is T3.5c's and its counts T3.13d's."""
    case = yaml.safe_load((CASES / "G-129.yaml").read_text(encoding="utf-8"))
    part = case["input"]["a"]
    day_2, day_3 = part["bars"][0]["close"], part["bars"][1]["close"]
    rows = {r["fact"]: r["value"] for r in case["expected"] if r["part"] == "a"}
    state = shares(part["holding"]["qty"])
    bar = np.array([day_3])
    inputs = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 2,
                           last_close=np.array([day_2]),
                           last_close_open_us=np.array([0]))  # fmt: skip
    result = step_session(state, inputs, SimConfig())
    assert result.value_minor == rows["day_3_holding_value_minor"]
    from_bar = int(position_values(state.qty, bar, 2).sum())
    assert from_bar == rows["day_3_value_from_the_bar_wrong"]
    print(f"G-129 (a) day 3: {result.value_minor / 100:,.2f}; from the bar: {from_bar / 100:,.2f}")


def g55_run(given: dict[str, Any], part: dict[str, Any],
            exit_value: dict[str, Any]) -> tuple[AccountState, SessionInputs, int]:  # fmt: skip
    """G-55's data through the loop, in cents, up to the terminal session x: the state at its
    start, its inputs, and the sleeve's value the session before, at the stale price. Session 1
    is the last trading day, a split of `part` takes effect at 2, and the distribution goes ex
    in the session after that; both receivables are paid after x."""
    days = tuple(dt.date.fromisoformat(f"2024-{d}") for d in
                 ("03-28", "03-29", "04-01", "04-02", "04-03", "04-04", "04-05"))  # fmt: skip
    opens = [dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in days]
    ref, split = given["ref_price"], part.get("split")
    each = part.get("distribution_per_share", given["distribution_per_share"])
    known = dt.datetime(2024, 3, 1, tzinfo=dt.UTC)
    event = {"instrument_id": "X", "ts_announced": known, "ts_terms_available": known,
             "status": "effective", "revision_of": None, "cash_per_share": None,
             "pay_date": None, "ratio_num": None, "ratio_den": None}  # fmt: skip
    ex, units = (3, ref / 2) if split else (2, ref)
    rows = [event | {"event_id": "D", "kind": "cash_dividend", "ts_effective": opens[ex],
                     "price_factor": 1 - each / units, "cash_per_share": each,
                     "pay_date": days[-1]}]  # fmt: skip
    if split:
        rows.append(event | split | {"event_id": "S", "kind": "split", "price_factor": 0.5,
                                     "ts_effective": opens[2]})  # fmt: skip
    exit_row = {"delisting_id": "G55", "instrument_id": "X", "last_trading_date": days[1],
                "exit_date": days[ex + 1], "ref_date": days[1], "ref_price": ref,
                "pay_date": days[-1]} | exit_value  # fmt: skip
    state, starts, stale = shares(given["qty"]), [], 0
    for n in range(1, ex + 2):
        starts.append((n, opens[n], state.qty))
        bar = np.array([ref if n == 1 else np.nan])
        last_open = np.array([micros(opens[min(n - 1, 1)])])
        inputs = SessionInputs(n, bar, bar, bar, np.ones(1, np.int64), 2,
                               actions=actions_at(rows, opens[n]),
                               before=actions_at(rows, opens[n - 1]), instruments=("X",),
                               prev_mark=np.array([ref]), calendar=days, currency="USD",
                               held_at_starts=tuple(starts), delistings=(exit_row,),
                               last_close=np.array([ref]),
                               last_close_open_us=last_open)  # fmt: skip
        if n <= ex:
            result = step_session(state, inputs, SimConfig())
            state, stale = result.state, result.value_minor
    return state, inputs, stale


def test_G55_distribution_counted_once() -> None:  # noqa: N802 - plan T3.22a's name
    """G-55 (a) to (e): the distribution booked at its ex-date, and with the terminal value
    151.30 in all. (a), and (e) which is (a) after a split, are `observed_only`'s 0, which the
    default stops on for a null `ret_policy` (E13), and (c)'s amount is not public by x: at x
    it is an entitlement of unknown amount, whose amount after the fact is read. (e)'s data
    also runs as (b). Not here:
    (f) a short, (g) the label, (h) a null flag (T3.22). Printed beside the v3 formula, the
    distribution counted twice."""
    case = yaml.safe_load((CASES / "G-55.yaml").read_text(encoding="utf-8"))
    given, parts = case["input"], case["input"]["parts"]
    observed = {"exit_value_status": "observed", "ret_observed": 0,
                "ret_observed_includes_distributions": True}  # fmt: skip
    got = []
    for name in "abcde":
        part = parts[name]
        exit_value = observed
        if name in "ae":
            exit_value = {"exit_value_status": "unobserved"}
        elif name == "c":
            exit_value = observed | {"ts_value_available": dt.datetime(2024, 5, 1, tzinfo=dt.UTC)}
        elif name == "d":
            exit_value = observed | {
                "ret_observed": part["ret_observed"],
                "ret_observed_includes_distributions": part["includes_distributions"]}  # fmt: skip
        state, inputs, stale = g55_run(given, part, exit_value)
        distribution = owed(state)
        if name in "ae":  # unobserved, no `ret_policy`: E13 by default (#1084 Decisions, 1)
            with pytest.raises(AccountingDataError, match="ret_policy is null"):
                step_session(state, inputs, SimConfig())
            only = SimConfig(delisting_policy=DelistingPolicy.OBSERVED_ONLY)
            done = step_session(state, inputs, only)
            kinds = done.state.receivable_kind.tolist()
            amounts = dict(zip(kinds, done.state.receivable_amount_minor.tolist(), strict=True))
            assert (done.state.qty.tolist(), amounts[2]) == ([0], distribution)
            terminal = amounts[TERMINAL_CASH]
        if name == "c":  # an entitlement of unknown amount at x, its amount after the fact
            done = step_session(state, inputs, SimConfig())
            assert (done.state.qty.tolist(), owed(done.state)) == ([0], distribution)
            (terminal,) = done.state.entitlement_amount_minor.tolist()
        if name in "bde":
            if name == "e":
                state, inputs, stale = g55_run(given, part, observed)
            done = step_session(state, inputs, SimConfig())
            kinds = done.state.receivable_kind.tolist()
            amounts = dict(zip(kinds, done.state.receivable_amount_minor.tolist(), strict=True))
            assert (done.state.qty.tolist(), amounts[2]) == ([0], distribution)
            if name == "e":
                assert amounts[TERMINAL_CASH] == terminal
            terminal = amounts[TERMINAL_CASH]
        # the stale price before x already holds the distribution once: 0.30 + 151.00
        assert stale == distribution + terminal
        got.append({"part": name, "distribution_minor": distribution, "terminal_minor": terminal,
                    "total_minor": distribution + terminal, "outcome": None})  # fmt: skip
        twice = int(given["qty"] * given["ref_price"] * 100 + 0.5) + distribution
        assert twice == 30_230
        print(f"G-55 ({name}) {(distribution + terminal) / 100:,.2f};"
              f" the v3 formula: {twice / 100:,.2f}")  # fmt: skip
    assert got == [r for r in case["expected"] if r["part"] in tuple("abcde")]


def week_view(days: tuple[dt.date, ...], names: tuple[str, ...], closes: list[list[float]],
              exits: tuple[dict[str, Any], ...]) -> c.MarketView:  # fmt: skip
    """`names` in cents over `days`, a session's close its open too, NaN no bar."""
    prices = np.array(closes)
    return c.MarketView(
        market="US", snapshot_id="G-121", producer="-", currency="USD", minor_unit=2,
        calendar=days, ts_open=tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC)
                                     for d in days),
        first=0, instruments=names, lot=np.ones(len(names), np.int64), open_price=prices,
        close_price=prices, obs_status=np.where(np.isnan(prices), -1, 0).astype(np.int8),
        halted_full_day=None, actions=lambda ts: ResolvedActions({}), delistings=exits,
    )  # fmt: skip


def targets_of(picks: dict[dt.date, dict[str, float]]) -> c.TargetFrame:
    """One decision a day of `picks`, its final weights as given."""
    ids = {day: f"US:{day:%Y%m%d}:US_close" for day in picks}
    rows = [{"decision_id": ids[day], "session_date": day, "instrument_id": name,
             "final_weight": w}
            for day, named in picks.items() for name, w in named.items()]  # fmt: skip
    text, day, weight = pa.string(), pa.date32(), pa.float64()
    schema = pa.schema([("decision_id", text), ("session_date", day), ("instrument_id", text),
                        ("final_weight", weight)])  # fmt: skip
    coverage = pa.table({"decision_id": pa.array(list(ids.values()), pa.string()),
                         "n_tied_at_cutoff": pa.array([0] * len(ids), pa.int32())})  # fmt: skip
    return c.TargetFrame(pa.Table.from_pylist(rows, schema=schema), coverage)


def exit_row(name: str, last: dt.date, x: dt.date, ref: float, ret: float,
             known: dt.datetime, pay: dt.date | None = None) -> dict[str, Any]:  # fmt: skip
    return {"delisting_id": f"G121-{name}", "instrument_id": name, "last_trading_date": last,
            "exit_date": x, "ref_date": last, "ref_price": ref,
            "exit_value_status": "observed", "ret_observed": ret, "ts_value_available": known,
            "pay_date": pay, "handled_by_event_id": None}  # fmt: skip


def stepwise(targets: c.TargetFrame, view: c.MarketView, start: AccountState) -> list[StepResult]:
    """The run session by session through `Feed` and the loop, its last to `close_mark`."""
    feed, state, decided, out = Feed(view), start, weights(targets, view), []
    for t in range(len(view.calendar)):
        if t < len(view.calendar) - 1:
            result = step_session(state, feed.inputs(t, state, decided.get(t)), SimConfig())
        else:
            inputs = feed.inputs(t, state)
            done = loop.run_phases(loop.Partial(state), inputs, SimConfig(), Phase.CLOSE_MARK)
            result = loop.finish(done, inputs, Phase.CLOSE_MARK)
        feed.seen(result)
        out.append(result)
        state = result.state
    return out


def held_into_exit(given: dict[str, Any], last: dt.date,
                   pending: list[Any] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """G-23's and G-42's run: one KR name held from the close of its last bar into its
    delisting, the weekdays to `last` its sessions, through `simulate` with no decision. Per
    session: the quantity, cash, receivables, the amount after the fact only `nav_economic`
    holds, `decision_value` and `nav_economic` (5.6.9). Into `pending` go the run's
    `pending_entitlements` (5.6.14)."""
    first = dt.date.fromisoformat(given["holding_at_close_of"])
    days = tuple(first + dt.timedelta(n) for n in range((last - first).days + 1)
                 if (first + dt.timedelta(n)).weekday() < 5)  # fmt: skip
    (bar,) = given["closes"]
    closes = [[bar["close"]], *([[math.nan]] * (len(days) - 1))]
    exit_ = dict(given["delisting"]) | {"delisting_id": "D", "instrument_id": "X",
                                        "ref_date": first, "handled_by_event_id": None}  # fmt: skip
    for key in ("last_trading_date", "exit_date", "pay_date"):
        exit_[key] = None if exit_[key] is None else dt.date.fromisoformat(exit_[key])
    exit_["ts_value_available"] = dt.datetime.fromisoformat(exit_["ts_value_available"])
    view = dataclasses.replace(week_view(days, ("X",), closes, (exit_,)), market="KR",
                               currency="KRW", minor_unit=0)  # fmt: skip
    start = shares(given["holding"]["qty"], given["cash_minor"])
    result = execution.simulate(targets_of({}), view, SimConfig(), start, None)
    if pending is not None:
        pending += result.pending_entitlements
    rows = []
    for day, step in zip(days, result.steps, strict=True):
        s, later = step.state, int(step.state.entitlement_amount_minor.sum())
        rows.append({"session": str(day), "qty": int(s.qty[0]), "cash_minor": s.cash_minor,
                     "receivable_minor": owed(s), "entitlement_after_fact_minor": later,
                     "decision_value_minor": step.value_minor,
                     "nav_economic_minor": step.value_minor + later})  # fmt: skip
    return rows


def test_G23() -> None:  # noqa: N802 - plan T3.11's name
    """G-23: three months on the stale close, then at the start of x, not a session later,
    the holding leaves for 400,000 won, public before x and paid there."""
    case = yaml.safe_load((CASES / "G-23.yaml").read_text(encoding="utf-8"))
    rows = {r["session"]: r for r in held_into_exit(case["input"], dt.date(2024, 6, 3))}
    for expected in case["expected"]:
        got = rows[expected["session"]]
        assert got["decision_value_minor"] == got["nav_economic_minor"]  # nothing unknown
        held = got["decision_value_minor"] - got["cash_minor"] - got["receivable_minor"]
        assert expected == {k: got[k] for k in ("session", "qty", "cash_minor")} | {
            "holding_value_minor": held, "receivable_minor": got["receivable_minor"],
            "nav_minor": got["nav_economic_minor"]}  # fmt: skip


MERGED = dt.datetime(2024, 4, 1, 0, 0, tzinfo=dt.UTC)  # a Monday's start


def merged_into_b(qty: int, prev: list[float], **terms: Any) -> StepResult:
    """Monday's start with `qty` shares of A, a sell order of A live, and A's stock merger
    into B effective then, 2 new shares for 3 old unless `terms` say; `prev` the two names'
    previous prices, A's and B's (NaN: B lists today)."""
    row = {"event_id": "M", "instrument_id": "A", "kind": "stock_merger", "status": "effective",
           "ts_effective": MERGED, "ts_announced": MERGED - dt.timedelta(days=30),
           "ts_terms_available": MERGED - dt.timedelta(days=30), "revision_of": None,
           "new_instrument_id": "B", "ratio_num": 2, "ratio_den": 3,
           "ratio_new_per_old": 2 / 3} | terms  # fmt: skip
    shares = np.array([qty, 0])
    state = dataclasses.replace(AccountState.start(2, 0), qty=shares, sellable_qty=shares,
                                avg_cost=np.array([9_000.0, np.nan]),
                                opened_session=np.array([0, -1]))  # fmt: skip
    state = o.add(state, instrument_idx=0, side=Side.SELL, requested_qty=qty,
                  decision_price=10_000.0, eligible_from_session=1)  # fmt: skip
    bar, before = np.array([15_000.0, 15_000.0]), MERGED - dt.timedelta(days=3)
    inputs = SessionInputs(1, bar, bar, bar, np.ones(2, np.int64), 0,
                           actions=actions_at([row], MERGED), before=actions_at([row], before),
                           instruments=("A", "B"), prev_mark=np.array(prev),
                           calendar=(dt.date(2024, 3, 29), dt.date(2024, 4, 1)),
                           currency="KRW")  # fmt: skip
    return step_session(state, inputs, SimConfig())


def rights_at_monday(held: list[dict[str, Any]], closes: list[float],
                     rights: str = "lapse") -> StepResult:  # fmt: skip
    """Monday 2024-04-01's start with each of `held`'s quantities, a `rights_issue` of each
    name with its `price_factor` effective then, Friday's closes `closes`, under `rights`."""
    names = tuple(h["instrument_id"] for h in held)
    known = MERGED - dt.timedelta(days=30)
    rows = [{"event_id": f"R{k}", "instrument_id": h["instrument_id"], "kind": "rights_issue",
             "status": "effective", "ts_effective": MERGED, "revision_of": None,
             "ts_announced": known, "ts_terms_available": known,
             "price_factor": h["price_factor"]} for k, h in enumerate(held)]  # fmt: skip
    shares = np.array([h["qty"] for h in held])
    state = dataclasses.replace(AccountState.start(len(names), 0), qty=shares,
                                sellable_qty=shares)  # fmt: skip
    bar, before = np.array(closes), MERGED - dt.timedelta(days=3)
    inputs = SessionInputs(1, bar, bar, bar, np.ones(len(names), np.int64), 0,
                           actions=actions_at(rows, MERGED), before=actions_at(rows, before),
                           instruments=names, prev_mark=np.array(closes),
                           calendar=(dt.date(2024, 3, 29), dt.date(2024, 4, 1)),
                           currency="KRW")  # fmt: skip
    return step_session(state, inputs, SimConfig(rights=c.RightsPolicy(rights)))


def lapsed(state: AccountState) -> tuple[int, int]:
    """The `rights_lapsed` rows: how many, and the sum of their estimated values."""
    rows = [a for k, a in zip(state.journal_kind.tolist(), state.journal_amount_minor.tolist(),
                              strict=True) if KINDS[k] == "rights_lapsed"]  # fmt: skip
    return len(rows), sum(rows)


def test_G47_rights_lapse_quantity_unchanged() -> None:  # noqa: N802 - plan T3.11's name
    """G-47 (5.6.12): under `rights = "lapse"` the holding stays 100, nothing is booked, and
    one `rights_lapsed` row records 100 x 10,000 x (1 - 0.95), not put into the account."""
    case = yaml.safe_load((CASES / "G-47.yaml").read_text(encoding="utf-8"))["input"]
    friday, monday = (row["close"] for row in case["closes"])
    held = [case["holding"] | {"price_factor": case["event"]["price_factor"]}]
    s = rights_at_monday(held, [friday]).state
    worth = s.cash_minor + int(position_values(s.qty, np.array([monday]), 0).sum())
    got = {"session": "2024-04-01", "qty": int(s.qty[0]), "cash_minor": s.cash_minor,
           "receivable_minor": int(s.receivable_amount_minor.sum()),
           "rights_lapsed": lapsed(s)[0], "rights_lapsed_value_minor": lapsed(s)[1],
           "nav_minor": worth}  # fmt: skip
    expected = yaml.safe_load((CASES / "G-47.yaml").read_text(encoding="utf-8"))["expected"]
    assert got == expected[1]
    assert journal_lines(s, 0) == {}  # no line of the bridge (5.9.1)


def test_G26() -> None:  # noqa: N802 - plan T3.11's name
    """G-26 (5.6.12): two held names' rights lapse, two rows of 50,000 and 60,000; under
    `rights = "fail"` the same start stops with E12."""
    case = yaml.safe_load((CASES / "G-26.yaml").read_text(encoding="utf-8"))
    held, closes = case["input"]["holdings"], [h["close"] for h in case["input"]["holdings"]]
    s = rights_at_monday(held, closes).state
    count, value = lapsed(s)
    got = {
        "rights": "lapse",
        "qty_T00261": int(s.qty[0]),
        "qty_T00262": int(s.qty[1]),
        "rights_lapsed": count,
        "rights_lapsed_value_minor": value,
        "error": None,
    }
    assert got == case["expected"][0]
    # the report's count and sum: an `assumptions` sentence (#1084, decided by the owner)
    assert rights_lapsed(s, "KRW", 0) == [
        "rights of rights offerings lapsed ([corporate_actions] rights = 'lapse'): 2,"
        " estimated value 110,000 KRW"]  # fmt: skip
    with pytest.raises(c.UnsupportedCorporateActionError) as stop:
        rights_at_monday(held, closes, "fail")
    assert stop.value.code == case["expected"][1]["error"]
    assert str(stop.value).splitlines()[2:7] == [
        "  what   KR:T00261 has a rights_issue (R0) taking effect on 2024-04-01 while held"
        " (100 shares)",
        "  where  table corporate_actions, key event_id=R0, column kind",
        "  why    [corporate_actions] rights = 'fail' stops on a held rights offering",
        "  fix    [corporate_actions] rights = 'lapse' (recorded), or exclude the security"
        " from the universe before it",
        "  more   spec 5.6.12; 6.6 E12"]  # fmt: skip


def test_G25() -> None:  # noqa: N802 - plan T3.11's name
    """G-25 (5.6.12): an `exchange_offer` on a held name is E12 under `unsupported = "fail"`,
    no stop on a name not held, and under `"cash_at_adjustment"` 100 x 10,000 x (1 - 0.9) of
    cash with one `approximated` row; without a price factor that policy is E12 too."""
    case = yaml.safe_load((CASES / "G-25.yaml").read_text(encoding="utf-8"))
    name, prev = case["input"]["event"]["instrument_id"], case["input"]["prev_close"]
    errors = []
    for (part, given), expected in zip(case["input"]["parts"].items(), case["expected"],
                                       strict=True):  # fmt: skip
        row = {"event_id": "X", "instrument_id": name, "kind": "exchange_offer",
               "status": "effective", "ts_effective": MERGED, "revision_of": None,
               "ts_announced": MERGED - dt.timedelta(days=30),
               "ts_terms_available": MERGED - dt.timedelta(days=30),
               "price_factor": given["price_factor"]}  # fmt: skip
        shares, bar = np.array([given["held_qty"]]), np.array([float(prev)])
        state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
        inputs = SessionInputs(1, bar, bar, bar, np.ones(1, np.int64), 0,
                               actions=actions_at([row], MERGED),
                               before=actions_at([row], MERGED - dt.timedelta(days=3)),
                               instruments=(name,), prev_mark=bar,
                               calendar=(dt.date(2024, 3, 29), dt.date(2024, 4, 1)),
                               currency="KRW")  # fmt: skip
        policy = c.UnsupportedPolicy(given["unsupported"])
        try:
            s = step_session(state, inputs, SimConfig(unsupported=policy)).state
        except c.UnsupportedCorporateActionError as stop:
            errors.append(str(stop))
            got = {"part": part, "error": stop.code, "run_completed": False,
                   "cash_minor": None, "approximated": 0}  # fmt: skip
        else:
            approximated = [KINDS[k] for k in s.journal_kind.tolist()].count("approximated")
            got = {"part": part, "error": None, "run_completed": True,
                   "cash_minor": s.cash_minor, "approximated": approximated}  # fmt: skip
        assert got == expected
    assert [e.splitlines()[2:6] for e in errors] == [[
        "  what   KR:T00025 has an exchange_offer (X) taking effect on 2024-04-01 while held"
        " (100 shares)",
        "  where  table corporate_actions, key event_id=X, column kind",
        "  why    the engine cannot tell what the holding becomes",
        "  fix    [corporate_actions] unsupported = 'cash_at_adjustment' (recorded), or exclude"
        " the security from the universe before it"], [
        "  what   KR:T00025 has an exchange_offer (X) taking effect on 2024-04-01 while held"
        " (100 shares)",
        "  where  table corporate_actions, key event_id=X, column price_factor",
        "  why    [corporate_actions] unsupported = 'cash_at_adjustment' pays q x prev_close x"
        " (1 - price_factor), and its price_factor is null",
        "  fix    ask the producer for price_factor, or exclude the security from the universe"
        " before it"]]  # fmt: skip


def spun_off(given: dict[str, Any]) -> execution.SimResult:
    """G-115's run: P held from the close of `holding_at_close_of`, its spinoff into S taking
    effect at a session's start, each name's closes NaN where it has no bar, no decision."""
    event, closes = given["event"], given["closes"]
    days = tuple(dt.date.fromisoformat(row["session"]) for row in closes["P"])
    bars = {name: {dt.date.fromisoformat(r["session"]): r["close"] for r in rows}
            for name, rows in closes.items()}  # fmt: skip
    prices = [[bars[name].get(day, math.nan) for name in ("P", "S")] for day in days]
    start = dt.datetime.fromisoformat(event["effective"]).replace(tzinfo=dt.UTC)
    known = start - dt.timedelta(days=30)
    row = {"event_id": "SP", "instrument_id": event["instrument_id"], "kind": event["kind"],
           "status": "effective", "ts_effective": start, "ts_announced": known,
           "ts_terms_available": known, "revision_of": None,
           "new_instrument_id": event["new_instrument_id"], "ratio_num": event["ratio_num"],
           "ratio_den": event["ratio_den"],
           "ratio_new_per_old": event["ratio_num"] / event["ratio_den"]}  # fmt: skip
    last = dt.datetime.max.replace(tzinfo=dt.UTC)  # None: after the fact, all of it
    view = dataclasses.replace(
        week_view(days, ("P", "S"), prices, ()),
        actions=lambda ts: actions_at([row], ts or last).actions,
    )
    held = np.array([given["holding"]["qty"], 0])
    state = dataclasses.replace(AccountState.start(2, given["cash_minor"]), qty=held,
                                sellable_qty=held, avg_cost=np.array([5_000.0, np.nan]),
                                opened_session=np.array([0, -1]))  # fmt: skip
    return execution.simulate(targets_of({}), view, SimConfig(), state, None)


def test_G115() -> None:  # noqa: N802 - plan T3.11's name
    """G-115 (5.6.12): 25 shares of S from 06-03, valued at 0 until S's first bar on 06-05,
    nothing made from P's price; then 25 x 8.00, all of it S's `price_pnl` that day (S has
    no flow, so its bridge line is its value's change); the run's one E30 counts 2 sessions."""
    case = yaml.safe_load((CASES / "G-115.yaml").read_text(encoding="utf-8"))
    result = spun_off(case["input"])
    rows, was = [], 0
    for day, step in list(zip(case["input"]["closes"]["P"], result.steps, strict=True))[1:]:
        s_value = int(position_values(step.state.qty, step.mark, 2)[1])
        rows.append({"session": day["session"], "s_qty": int(step.state.qty[1]),
                     "s_value_minor": s_value, "s_unvalued": int(not step.mark[1] > 0),
                     "s_price_pnl_minor": s_value - was,
                     "nav_decision_minor": step.value_minor,
                     "nav_economic_minor": step.value_minor})  # nothing after the fact # fmt: skip
        was = s_value
    holdings, sessions = result.unvalued
    rows.append({"run": "counts", "unvalued_holdings": sessions,
                 "e30": len(unvalued_lines(holdings, sessions))})  # fmt: skip
    assert rows == case["expected"]
    assert result.state.avg_cost[1] == 0.0  # S's shares carry no cost (#1084 Decisions, 17)
    assert unvalued_lines(holdings, sessions) == [
        "E30 1 spun-off holding was valued at 0 before its first bar, for 2 sessions"
        " (unvalued_holdings 2)"]  # fmt: skip


def test_G24() -> None:  # noqa: N802 - plan T3.11's name
    """G-24, a stock merger's conversion and its fraction's cash (5.6.12): 101 shares of A at
    an average 9,000, 2 new for 3 old, B's previous close 14,000: 67 shares of B, tradable at
    once (#1084 Decisions, 13), carrying 909,000 of cost; the 1/3 of a share is 4,667 of cash
    (4,666.67 rounded once); A's sell order is `CANCELLED(merged)`."""
    done = merged_into_b(101, [10_000.0, 14_000.0])
    s = done.state
    assert (s.qty.tolist(), s.sellable_qty.tolist(), s.cash_minor) == ([0, 67], [0, 67], 4_667)
    assert s.avg_cost[1] * 67 == pytest.approx(909_000.0)
    assert math.isnan(s.avg_cost[0])
    rows = list(
        zip(
            [KINDS[k] for k in s.journal_kind.tolist()],
            s.journal_instrument_idx.tolist(),
            s.journal_qty_delta.tolist(),
            s.journal_amount_minor.tolist(),
            strict=True,
        )
    )
    assert rows == [("share_change", 0, -101, 0), ("share_change", 1, 67, 0),
                    ("cash_in_lieu", 1, 0, 4_667)]  # fmt: skip
    assert [(e.kind, e.reason) for _, e in done.events] == [("CANCELLED", "merged")]
    # B lists today, with no close before: A's 10,000 by the ratio, 15,000 a new share, and
    # the 1/3 of a share 5,000 (Decisions, 15).
    assert merged_into_b(101, [10_000.0, math.nan]).state.cash_minor == 5_000
    # A merger that is a whole number of new shares pays nothing.
    assert merged_into_b(99, [10_000.0, 14_000.0]).state.cash_minor == 0


def test_G42_recovery_known_later() -> None:  # noqa: N802 - plan T3.11's name
    """G-42: at x the holding leaves for an entitlement of unknown amount, out of
    `decision_value` and in `nav_economic` after the fact, until the first session after its
    publication on a Saturday, when it is a receivable in both; the pay date is after the run
    (INV-01, #1048's stop A)."""
    case = yaml.safe_load((CASES / "G-42.yaml").read_text(encoding="utf-8"))
    rows = {r["session"]: r for r in held_into_exit(case["input"], dt.date(2024, 12, 30))}
    for expected in case["expected"]:
        got = rows[expected["session"]]
        assert expected == {k: got[k] for k in expected}
    assert len(case["expected"]) == 8
    # A run that ends before the publication lists it, its amount empty (5.6.14).
    pending: list[dict[str, Any]] = []
    held_into_exit(case["input"], dt.date(2024, 12, 6), pending)
    assert pending == [{"instrument_id": "X", "kind": "delisting", "qty": 100,
                        "amount_minor": None}]  # fmt: skip


def test_G121b_terminal_cash_funds_the_next_open() -> None:  # noqa: N802 - plan T3.12's name
    """G-121 (b), case 2: X, 100 held, leaves on Friday 2024-03-08 (x) for 5,000.00 paid on
    Wednesday 03-13; Tuesday's decision buys 80 Y at 50.00 (0.8 of the 5,000.00 owed). At
    Wednesday's start cash is 5,000.00 and the receivable 0, and the buy fills at its open.
    Through `simulate` and session by session, the same rows; Thursday 03-14 ends the run, so
    that Wednesday is a whole session, by `step_session`."""
    case = yaml.safe_load((CASES / "G-121.yaml").read_text(encoding="utf-8"))
    given = case["input"]["b"]
    days = tuple(dt.date(2024, 3, d) for d in (6, 7, 8, 11, 12, 13, 14))
    x, pay = (dt.date.fromisoformat(given[k]) for k in ("x", "pay_date"))
    price = given["buy"]["open_of_2024_03_13"]
    amount = given["terminal_amount_minor"] / 100 / price  # ref 50.00 on 100 shares, ret 0
    known = dt.datetime(2024, 3, 7, 12, tzinfo=dt.UTC)  # before x's start
    row = exit_row("X", days[1], x, price, 0.0, known, pay)
    closes = [[price, price], [price, price], *([[math.nan, price]] * 5)]
    view = week_view(days, ("X", "Y"), closes, (row,))
    decided = dt.date.fromisoformat(given["buy"]["decision_session"])
    weight = given["buy"]["qty"] * price * 100 / given["terminal_amount_minor"]
    targets = targets_of({decided: {"Y": weight}})
    start = dataclasses.replace(AccountState.start(2, given["cash_before_minor"]),
                                qty=np.array([int(amount), 0]),
                                sellable_qty=np.array([int(amount), 0]))  # fmt: skip
    runs = [execution.simulate(targets, view, SimConfig(), start, None).steps,
            tuple(stepwise(targets, view, start))]  # fmt: skip
    for steps in runs:
        wednesday = steps[days.index(pay)]
        rows = []
        for phase in (Phase.SESSION_START, Phase.OPEN):
            then = wednesday.after[phase]
            fills = [e.qty for p, e in wednesday.events if p is phase and e.kind == "fill"]
            rows.append({"part": "b", "moment": f"{pay} {phase.name.lower()}",
                         "cash_minor": then.cash_minor, "receivable_minor": owed(then),
                         "buy_fill_qty": fills[0] if fills else None})  # fmt: skip
        assert rows == [r for r in case["expected"] if r["part"] == "b"]
    assert repr(runs[0]) == repr(runs[1])  # the same rows, the same steps


def test_G121c_missing_bars_then_delisting() -> None:  # noqa: N802 - plan T3.12's name
    """G-121 (c), case 1: A, B and C, one share each at 100.00; C has no bar from day 4 and
    leaves on day 6 for 100.00 x (1 - 0.5). Days 4 and 5 value C at its last close (stale,
    not a halt that blocks it for ever), day 6 by its terminal amount; no NAV is NaN, and
    the run completes."""
    case = yaml.safe_load((CASES / "G-121.yaml").read_text(encoding="utf-8"))
    given = case["input"]["c"]
    days = tuple(dt.date(2024, 3, d) for d in (4, 5, 6, 7, 8, 11))  # days 1 to 6
    leaving = given["C_delisting"]
    known = dt.datetime(2024, 3, 8, 12, tzinfo=dt.UTC)  # before day 6's start
    row = exit_row("C", days[given["names"]["C"]["last_bar_day"] - 1],
                   days[leaving["x_day"] - 1], leaving["ref_price"], leaving["ret_observed"],
                   known)  # fmt: skip
    close = given["names"]["A"]["close"]
    closes = [[close, close, close if day < 3 else math.nan] for day in range(6)]
    view = week_view(days, ("A", "B", "C"), closes, (row,))
    start = dataclasses.replace(AccountState.start(3, given["capital_minor"] - 30_000),
                                qty=np.ones(3, np.int64),
                                sellable_qty=np.ones(3, np.int64))  # fmt: skip
    run = execution.simulate(targets_of({}), view, SimConfig(), start, None)
    rows = [{"part": "c", "moment": f"day {n} close_mark",
             "nav_minor": run.steps[n - 1].value_minor,
             "nav_is_nan": math.isnan(float(run.steps[n - 1].value_minor))}
            for n in (3, 4, 5, 6)]  # fmt: skip
    rows.append({"part": "c", "moment": "end of run", "run_completed": len(run.steps) == 6})
    assert rows == [r for r in case["expected"] if r["part"] == "c"]
    # `value_minor` is whole minor units, so the NaN the case means is a held name's price:
    # every held name has a finite valuation price on every day.
    assert all(np.isfinite(s.mark[s.state.qty != 0]).all() for s in run.steps)
    assert [int(s.mark_status[2]) for s in run.steps[3:5] if s.mark_status is not None] == [
        mk.MarkStatus.STALE] * 2  # fmt: skip


def one_name(root: Path, price: int) -> Path:
    """A KR package of one instrument whose every price is `price`, with no corporate
    action: the first week of 2019 is nothing but the lot's arithmetic."""
    make_snapshot(root, preset="small", markets=("KR",), n_kr=1,
                  start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29))  # fmt: skip
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in data["datasets"]:
        if dataset["name"] not in ("bars_1d", "corporate_actions"):
            continue
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            for name in {"open", "high", "low", "close"} & set(table.column_names):
                flat = pa.array([price] * table.num_rows, table.schema.field(name).type)
                table = table.set_column(table.schema.get_field_index(name), name, flat)
            if dataset["name"] == "corporate_actions":
                table = table.slice(0, 0)
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


def with_lot(source: Path, at: Path, lot: int | None) -> Path:
    """A copy of `source` whose instrument has `lot` as its `lot_size`, rehashed."""
    shutil.copytree(source, at)
    data = json.loads((at / "tds.json").read_text(encoding="utf-8"))
    (files,) = [d["files"] for d in data["datasets"] if d["name"] == "instruments"]
    for f in files:
        table = pq.read_table(part := at / f["path"])
        k = table.schema.get_field_index("lot_size")
        given = pa.array([lot] * table.num_rows, table.schema.field(k).type)
        pq.write_table(table.set_column(k, "lot_size", given), part)
        f.update(bytes=part.stat().st_size)
    (at / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(at)
    return at


def test_G133_lot_from_pack_or_E13(  # noqa: N802 - plan T3.13c's name
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G-133 (a) to (d) through `nx.backtest` of one instrument, the whole of the capital on
    it. The manifest's `assumptions` is read (#919 Decisions, 1); the run saves no
    quantity, so the session loop's result is read as it goes by."""
    case = yaml.safe_load((CASES / "G-133.yaml").read_text(encoding="utf-8"))
    given, name = case["input"], case["input"]["instrument_id"]
    # Its volume above the order, one ADV session enough: the volume cap is not this case's.
    source = one_name(tmp_path / "source", given["price"])
    uncapped(source)
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    family += "".join(f"[execution]\n{k} = {v}\n" for k, v in UNCAPPED.items())
    (tmp_path / "nexusbt.toml").write_text(family, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    looped: list[tuple[list[int], execution.SimResult]] = []  # the loop's lots, its result

    def watched(*asked: Any) -> execution.SimResult:
        looped.append((asked[1].lot.tolist(), execution.simulate(*asked)))
        return looped[-1][1]

    monkeypatch.setattr("nexusbt.api._run.simulate", watched)
    pack = load_pack("KR")
    assert pack["orders"]["lot_size"] == given["parts"]["a"]["pack_lot_size"]
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(1))  # fmt: skip

    def recorded() -> list[int]:  # the index's run rows and pins
        with closing(sqlite3.connect(tmp_path / "runs" / "index.sqlite")) as db:
            asked = ("SELECT COUNT(*) FROM runs", "SELECT COUNT(*) FROM pins")
            return [db.execute(q).fetchone()[0] for q in asked]

    def backtest(root: Path) -> Run:
        with warnings.catch_warnings():  # the package has no data root: E30, `retention`
            warnings.filterwarnings("ignore", message="DataProfileWarning")
            warnings.filterwarnings("ignore", message=".*no entry file")
            return nx.backtest(strategy, snapshot=str(root), capital=given["target_value_minor"],
                               start="2019-01-07", end="2019-01-11")  # fmt: skip

    wanted, got = {r["part"]: r for r in case["expected"]}, []
    for part, inputs in given["parts"].items():
        root = with_lot(source, tmp_path / part, inputs["lot_size"])
        own = dict(pack)
        if inputs["pack_lot_size"] is None:  # (c): a test's own pack, without the lot
            own["orders"] = {k: v for k, v in pack["orders"].items() if k != "lot_size"}
        monkeypatch.setattr("nexusbt.data._view.load_pack", lambda _, own=own: own)
        looped.clear()
        row: dict[str, Any] = {"part": part, "shares": None, "error": None, "assumptions": None}
        if wanted[part]["error"] is not None:
            row["lot"] = inputs["lot_size"]  # none was taken: the row's is the one given
            before = recorded()  # (a) and (b) have run: the index is there
            with pytest.raises(AccountingDataError, match=name) as refused:  # naming it
                backtest(root)
            assert not looped  # before any session
            assert recorded() == before  # before the run: no row, no pin (Decisions, 37)
            row["error"] = refused.value.code
        else:
            run = backtest(root)
            (((row["lot"],), result),) = looped
            (row["shares"],) = result.state.qty.tolist()
            assert run.manifest is not None
            said = [s for s in run.manifest["assumptions"] if s.startswith("lot ")]
            row["assumptions"] = "; ".join(said) or None
        got.append(row)
    assert got == case["expected"]
