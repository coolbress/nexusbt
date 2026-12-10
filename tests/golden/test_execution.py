"""The execution cases against the engine (spec 8.2, 5.6.3): the session loop."""

from __future__ import annotations

import csv
import datetime as dt
import math
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pytest
import yaml

import nexusbt.contracts as c
import nexusbt.execution as execution
from nexusbt.accounting import AccountState
from nexusbt.config.packs import load_pack
from nexusbt.contracts import (
    ExecutionAtPolicy,
    OrderTypePolicy,
    Phase,
    SessionInputs,
    VolumeCapPolicy,
)
from nexusbt.execution import SimConfig, _sizing, _step, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Status
from nexusbt_tds.actions import resolve

OBS = {"traded": 0, "no_trade": 1, "halted": 2, "missing": 3}

pytestmark = pytest.mark.golden

CASES = Path(__file__).parent / "cases"


def test_G15() -> None:  # noqa: N802 - plan T3.4's name
    """G-15: a buy of 500 that a halt carries over is `CANCELLED(replaced)` by the next
    decision, and only that decision's order of 300 fills. Every row of the case is read from
    the loop's states and events; the stale valuation price of the halted session is the last
    close before it (no event took effect), as 5.6.3 (6) gives it."""
    case = yaml.safe_load((CASES / "G-15.yaml").read_text(encoding="utf-8"))
    settings, placed = case["settings"], case["settings"]["execution"]
    assert (placed, settings["costs"], settings["cost_reserve_bps"]) == (
        {"at": "open", "order": "market", "tif": "gtc"}, {"profile": "none"}, 0)  # fmt: skip
    config = SimConfig(at=ExecutionAtPolicy(placed["at"]), tif=placed["tif"],
                       order_type=OrderTypePolicy(placed["order"]))  # fmt: skip
    weights = {t["decision"]: t["weight"] for t in case["input"]["targets"]}
    state, last_close = AccountState.start(1, settings["capital_minor"]), math.nan
    seen: dict[tuple[str, str], tuple[AccountState, AccountState, dict[int, str | None], int]] = {}
    why: list[tuple[str, str, int, str, str | None]] = []
    for n, bar in enumerate(case["bars"]["bars_1d"], start=1):
        day = bar["session_date"]
        price = {k: np.array([math.nan if bar[k] is None else bar[k]]) for k in ("open", "close")}
        last_close = last_close if bar["close"] is None else bar["close"]
        target = np.array([weights[day]]) if day in weights else None
        inputs = SessionInputs(n, price["open"], price["close"], np.array([last_close]),
                               np.array([settings["lot_size"]]), 0, target)  # fmt: skip
        result = step_session(state, inputs, config)
        states, v = result.after, result.value_minor
        why += [(day, p.name, e.order_seq, e.kind, e.reason) for p, e in result.events if e.reason]
        for phase in Phase:
            reasons = {e.order_seq: e.reason for p, e in result.events if p is phase}
            before = states[phase - 1] if phase else state
            seen[day, phase.name.lower()] = (before, states[phase], reasons, v)
        state = result.state
    for row in case["expected"]:
        before, after, reasons, value = seen[row["session"], row["phase"]]
        if row["order"] is None:  # the sleeve: its cash, its holding and its value
            assert (after.cash_minor, int(after.qty[0])) == (row["cash_minor"], row["qty"])
            assert row["value_minor"] in (None, value)
            continue
        k = row["order"] - 1
        assert Status(after.order_status[k]).name == row["status"]
        assert reasons.get(k) == row["reason"]
        assert row["order_qty"] in (None, int(after.order_requested_qty[k]))
        filled_before = int(before.order_filled_qty[k]) if k < len(before.order_seq) else 0
        assert row["fill_qty"] in (None, int(after.order_filled_qty[k]) - filled_before)
    assert len(case["expected"]) == 9
    # The case's note: the one reason-carrying event of the run is the decision's `replaced`.
    assert why == [("2020-01-03", "DECISION", 0, "CANCELLED", "replaced")]
    # The quantities the case leaves null: the replaced order keeps nothing remaining, and the
    # one that filled has nothing left (#911 Decisions; requested / filled / cancelled /
    # remaining).
    found = [[int(getattr(state, f"order_{k}_qty")[row]) for k in
              ("requested", "filled", "cancelled", "remaining")] for row in range(2)]  # fmt: skip
    assert found == [[500, 0, 500, 0], [300, 300, 0, 0]]
    assert state.order_decision_price.tolist() == [10_000.0, 10_000.0]  # the second: stale
    assert (state.cash_minor, state.qty.tolist()) == (7_000_000, [300])


def test_G01() -> None:  # noqa: N802 - plan T3.5c's name
    """G-01: a buy of 990 decided at a close fills at the next session's open, under the
    default cost profile `none`: no cost is booked (#1085 Decisions, 1; ADR 0057), so every
    cell of the case is a plain equality with the loop's states and events."""
    case = yaml.safe_load((CASES / "G-01.yaml").read_text(encoding="utf-8"))
    settings, placed = case["settings"], case["settings"]["execution"]
    assert settings["costs"] == {"profile": "none"}  # SimConfig's default
    config = SimConfig(at=ExecutionAtPolicy(placed["at"]), tif=placed["tif"],
                       order_type=OrderTypePolicy(placed["order"]))  # fmt: skip
    weights = {t["decision"]: t["weight"] for t in case["input"]["targets"]}
    state = AccountState.start(1, settings["capital_minor"])
    seen = {}
    for n, bar in enumerate(case["tiny"]["bars_1d"], start=1):
        day, close = bar["session_date"], np.array([float(bar["close"])])
        target = np.array([weights[day]]) if day in weights else None
        inputs = SessionInputs(n, np.array([float(bar["open"])]), close, close,
                               np.ones(1, np.int64), 0, target)  # fmt: skip
        result = step_session(state, inputs, config)
        for phase in Phase:
            fills = [e for p, e in result.events if p is phase and e.kind == "fill"]
            seen[day, phase.name.lower()] = (result.after[phase], fills, result.value_minor)
        state = result.state
    for row in case["expected"]:
        after, fills, value = seen[row["session"], row["phase"]]
        assert row["cost_minor"] in (None, 0)
        assert row["order_qty"] in (None, int(after.order_requested_qty[0]))
        if row["fill_qty"] is not None:
            [fill] = fills
            assert (fill.qty, fill.price, -fill.cash_minor) == (
                row["fill_qty"], row["fill_price"], row["notional_minor"])  # fmt: skip
        assert int(after.qty[0]) == row["qty"]
        assert after.cash_minor == row["cash_minor"]
        assert row["value_minor"] in (None, value)
    assert len(case["expected"]) == 4
    # By hand: 10,000,000 - 990 x 10,000, and 990 x 10,200 + 100,000.
    assert (state.cash_minor, result.value_minor) == (100_000, 10_198_000)


def test_G129_open_not_positive_blocks_the_fill() -> None:  # noqa: N802 - plan T3.5c's name
    """G-129 (b): an order due at an open of -1.00 is `blocked(no_open)` and the run is not
    stopped. The case gives the bar of day 3 alone; the close of 10.00 on day 2, at which the
    order is decided, is this test's. The case's other rows of (b) are the read's count of
    such bars and the check at `verify = "full"`, not the loop's."""
    case = yaml.safe_load((CASES / "G-129.yaml").read_text(encoding="utf-8"))
    part = case["input"]["b"]
    [bar] = part["bars"]
    assert (part["order"], bar["obs_status"], bar["open"]) == (
        {"type": "market", "at": "open", "due": "day 3"}, "traded", -1.0)  # fmt: skip
    config, one, ten = SimConfig(), np.ones(1, np.int64), np.array([10.0])
    start = AccountState.start(1, 100_000)  # 1,000.00 in cents: a buy of 100 at 10.00
    all_in = SessionInputs(2, ten, ten, ten, one, 2, np.array([1.0]))
    decided = step_session(start, all_in, config)
    assert decided.state.order_requested_qty.tolist() == [100]
    day3 = SessionInputs(3, np.array([bar["open"]]), np.array([math.nan]), ten, one, 2, None,
                         np.zeros(1, np.int8))  # fmt: skip
    result = step_session(decided.state, day3, config)  # it returns: the run goes on
    facts = {r["fact"]: r["value"] for r in case["expected"] if r["part"] == "b"}
    [event] = [e for p, e in result.events if p is Phase.OPEN]
    assert f"{event.kind}({event.reason})" == facts["day_3_open_order"] == "blocked(no_open)"
    assert facts["run_stopped"] is False
    assert (result.state.cash_minor, result.state.qty.tolist()) == (100_000, [0])


def test_G12() -> None:  # noqa: N802 - plan T3.5d's name
    """G-12: two buys sized at the closes open higher, and the cash does not cover them: each
    is scaled by the same k and floored, the part not bought is cancelled, not carried over,
    and the cash left is not spent on another share (5.6.7). Zero costs, as the case says."""
    case = yaml.safe_load((CASES / "G-12.yaml").read_text(encoding="utf-8"))
    settings, bars = case["settings"], case["bars"]["bars_1d"]
    placed = settings["execution"]
    assert settings["costs"] == {"profile": "none"}
    config = SimConfig(at=ExecutionAtPolicy(placed["at"]), tif=placed["tif"],
                       order_type=OrderTypePolicy(placed["order"]))  # fmt: skip
    ids = sorted({b["instrument_id"] for b in bars})
    weights = {(t["decision"], t["instrument_id"]): t["weight"] for t in case["input"]["targets"]}
    state, lot = AccountState.start(len(ids), settings["capital_minor"]), np.ones(2, np.int64)
    seen = {}
    for n, day in enumerate(sorted({b["session_date"] for b in bars}), start=1):
        row = {b["instrument_id"]: b for b in bars if b["session_date"] == day}
        opens = np.array([float(row[i]["open"]) for i in ids])
        closes = np.array([float(row[i]["close"]) for i in ids])
        target = np.array([weights.get((day, i), 0.0) for i in ids])
        inputs = SessionInputs(n, opens, closes, closes, lot, 0, target if target.any() else None)
        result = step_session(state, inputs, config)
        for phase in Phase:
            events = [e for p, e in result.events if p is phase]
            seen[day, phase.name.lower()] = (result.after[phase], events, result.value_minor)
        state = result.state
    for row in case["expected"]:
        after, events, value = seen[row["session"], row["phase"]]
        if row["instrument_id"] is None:  # the sleeve: its cash once the phase is done
            assert after.cash_minor == row["cash_minor"]
            assert row["value_minor"] in (None, value)
            continue
        k = ids.index(row["instrument_id"])  # one order an instrument, in the instruments' order
        assert int(after.qty[k]) == row["qty"]
        assert row["order_qty"] in (None, int(after.order_requested_qty[k]))
        if row["phase"] == "open":
            fill, cut = [e for e in events if e.order_seq == k]
            assert (fill.kind, fill.qty, fill.price, -fill.cash_minor) == (
                "fill", row["fill_qty"], row["fill_price"], row["notional_minor"])  # fmt: skip
            assert (cut.kind, cut.reason, cut.qty) == (
                "qty_cancelled", "insufficient_cash", row["cancelled_qty"])  # fmt: skip
            assert cut.price == row["fill_price"]  # the price it was not bought at
            assert (int(after.order_cancelled_qty[k]), int(after.order_remaining_qty[k]),
                    Status(after.order_status[k]).name) == (
                row["cancelled_qty"], row["remaining_qty"], row["status"])  # fmt: skip
    assert len(case["expected"]) == 9
    assert seen["2020-01-06", "open"][1] == []  # nothing pending: no order event there
    # By hand: 578 and 192 bought for 9,985,800, 22 and 8 cancelled, 14,200 won left.
    assert (state.qty.tolist(), state.order_cancelled_qty.tolist(), state.cash_minor) == (
        [578, 192], [22, 8], 14_200)  # fmt: skip


def g120(part: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One part of G-120: its input, and its expected values by metric."""
    case = yaml.safe_load((CASES / "G-120.yaml").read_text(encoding="utf-8"))
    return case["input"][part], {r["metric"]: r["value"] for r in case["expected"]
                                 if r["part"] == part}  # fmt: skip


def test_G120_sell_funds_buy() -> None:  # noqa: N802 - plan T3.5d's name
    """G-120 (a): with no cash, a sell of 100 and a buy of 90 decided at the same close both
    fill at the next open of 50.00: the sell first, and its proceeds pay for the buy. The case
    names no instruments: here the buy's sorts before the sell's, so an engine that took the
    orders by instrument would buy nothing. The close of 50.00 they are decided at is this
    test's: 0.9 of the 5,000.00 the holding is worth is 90 shares."""
    given, facts = g120("a")
    sell, buy = given["orders"]
    assert (given["cash_minor"], sell) == (0, {"side": "sell", "qty": 100, "open": 50.0})
    assert buy == {"side": "buy", "qty": 90, "open": 50.0}
    held = np.array([0, sell["qty"]])
    start = replace(AccountState.start(2, given["cash_minor"]), qty=held, sellable_qty=held)
    price, lot, config = np.array([buy["open"], sell["open"]]), np.ones(2, np.int64), SimConfig()
    decide = SessionInputs(1, price, price, price, lot, 2, np.array([0.9, 0.0]))
    decided = step_session(start, decide, config).state
    result = step_session(decided, SessionInputs(2, price, price, price, lot, 2), config)
    state = result.state
    fills = [(e.kind, int(state.order_instrument_idx[e.order_seq]), e.qty, e.cash_minor)
             for p, e in result.events if p is Phase.OPEN]  # fmt: skip
    spent = facts["cash_after_minor"] - facts["cash_after_sell_minor"]
    assert fills == [("fill", 1, sell["qty"], facts["cash_after_sell_minor"]),
                     ("fill", 0, facts["buy_fill_qty"], spent)]  # fmt: skip
    assert state.order_cancelled_qty.tolist() == [0, facts["buy_cancelled_qty"]]
    assert (state.cash_minor, state.qty.tolist()) == (facts["cash_after_minor"], [90, 0])
    assert (facts["cash_after_sell_minor"], facts["cash_after_minor"]) == (500_000, 50_000)


def test_G120_gap_up_shortfall() -> None:  # noqa: N802 - plan T3.5d's name
    """G-120 (b): ten equal targets sized at a close of 1,000 won, every open 5% higher: every
    buy is scaled by the same k, the spend stays within the cash, and the rest is cancelled,
    not carried over."""
    given, facts = g120("b")
    n = given["targets"]
    close, opens = np.full(n, float(given["decision_close"])), np.full(n, float(given["open"]))
    lot, config = np.ones(n, np.int64), SimConfig()
    decide = SessionInputs(1, close, close, close, lot, 0, np.full(n, 1 / n))
    decided = step_session(AccountState.start(n, given["cash_minor"]), decide, config).state
    assert decided.order_requested_qty.tolist() == [facts["order_qty_each"]] * n
    assert int(_step.need(decided.order_remaining_qty, opens, 0).sum()) == facts["need_minor"]
    result = step_session(decided, SessionInputs(2, opens, opens, opens, lot, 0), config)
    state, events = result.state, [e for _, e in result.events]
    assert state.order_filled_qty.tolist() == [facts["fill_qty_each"]] * n
    assert state.order_cancelled_qty.tolist() == [facts["cancelled_qty_each"]] * n
    assert {e.reason for e in events if e.kind == "qty_cancelled"} == {facts["cancel_reason"]}
    assert -sum(e.cash_minor for e in events if e.kind == "fill") == facts["spend_minor"]
    assert state.cash_minor == facts["cash_after_minor"]
    assert state.order_remaining_qty.tolist() == [0] * n  # cancelled, not carried over
    assert set(state.order_status.tolist()) == {Status.CANCELLED}
    # By hand: 100 each, 95 bought and 5 cancelled each, 997,500 spent, 2,500 won left.
    assert (state.qty.tolist(), state.cash_minor) == ([95] * 10, 2_500)


def test_G30() -> None:  # noqa: N802 - plan T3.12's name
    """G-30 through `simulate` (5.6.14): the run stops after the last session's `close_mark`;
    the sell blocked by the halt is left open, its `blocked` event carrying the 48 that carry
    over (#914 Decisions, 21), and the dividend is left a receivable. The case gives no bar for
    2020-01-06; the test gives it 9,500, which no expected value reads."""
    case = yaml.safe_load((CASES / "G-30.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    name, event = given["holding"]["instrument_id"], given["event"]
    days = tuple(dt.date(2020, 1, d) for d in (2, 3, 6, 7, 8, 9, 10, 13, 14, 15))  # XKRX
    opens = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in days)
    known = dt.datetime.fromisoformat(event["ts_announced"])
    dividend = {"event_id": "G30", "instrument_id": name, "kind": event["kind"],
                "ts_effective": opens[days.index(dt.date.fromisoformat(event["ex_date"]))],
                "ts_announced": known, "ts_terms_available": known, "status": event["status"],
                "revision_of": None, "cash_per_share": float(event["cash_per_share"]),
                "pay_date": dt.date.fromisoformat(event["pay_date"]), "pay_date_status": None,
                "ratio_num": None, "ratio_den": None, "currency": None,
                "gross_or_net": event["gross_or_net"]}  # fmt: skip
    bars = {dt.date.fromisoformat(b["session_date"]): b for b in given["bars"]}
    closes = [9_500.0, *(np.nan if bars[d]["close"] is None else float(bars[d]["close"])
                         for d in days[3:5])]  # fmt: skip
    status = [0, *(OBS[bars[d]["obs_status"]] for d in days[3:5])]
    table = pa.Table.from_pylist([dividend])
    view = c.MarketView(
        market="KR", snapshot_id="G-30", producer="-", currency="KRW", minor_unit=0,
        calendar=days, ts_open=opens, first=2, instruments=(name,), lot=np.ones(1, np.int64),
        open_price=np.array([[c] for c in closes]), close_price=np.array([[c] for c in closes]),
        obs_status=np.array([[s] for s in status], np.int8), halted_full_day=None,
        actions=lambda ts: c.ResolvedActions(resolve(table, ts).chains),
        close_before=np.array([9_500.0]), close_before_session=np.array([1]),
    )  # fmt: skip
    decision = dt.date.fromisoformat(given["targets"][0]["decision"])
    decision_id = f"KR:{decision:%Y%m%d}:KR_close"
    targets = c.TargetFrame(
        pa.table({"decision_id": [decision_id], "session_date": [decision],
                  "instrument_id": [name], "final_weight": [given["targets"][0]["weight"]]}),
        pa.table({"decision_id": [decision_id], "n_tied_at_cutoff": pa.array([0], pa.int32())}),
    )  # fmt: skip
    start = replace(AccountState.start(1, given["cash_minor"]),
                    qty=np.array([given["holding"]["qty"]]),
                    sellable_qty=np.array([given["holding"]["qty"]]))  # fmt: skip
    config = SimConfig(at=ExecutionAtPolicy(given["execution"]["at"]),
                       tif=given["execution"]["tif"])  # fmt: skip
    run = execution.simulate(targets, view, config, start, None)
    assert view.calendar[run.sessions[-1]].isoformat() == given["last_session"]
    [left] = run.final_open_orders
    [owed] = run.unpaid_receivables
    got = {"final_qty": int(run.state.qty[0]), "final_cash_minor": run.state.cash_minor,
           "final_nav_minor": run.steps[-1].value_minor,
           "final_open_orders": len(run.final_open_orders), "open_order_side": left["side"],
           "open_order_remaining_qty": left["remaining_qty"],
           "unpaid_receivables_minor": owed["amount_minor"],
           "forced_liquidation_fills": sum(e.kind == "fill" for s in run.steps
                                           for _, e in s.events)}  # fmt: skip
    assert got == {row["metric"]: row["value"] for row in case["expected"]}
    assert len(got) == len(case["expected"])
    last = [(p.name, e.kind, e.reason, e.qty) for p, e in run.steps[-1].events]
    assert ("OPEN", "blocked", "halted", 48) in last  # carried over, the order's remainder
    assert view.calendar[owed["pay_session"]] == dividend["pay_date"]  # after the run


def _sessions(bars: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """A case's bar rows by session: `sessions: "1 to 20"` or `"1, 2, 3"` or `"0"`."""
    out: dict[int, dict[str, Any]] = {}
    for row in bars:
        given = str(row["sessions"])
        if " to " in given:
            low, high = map(int, given.split(" to "))
            numbers = list(range(low, high + 1))
        else:
            numbers = [int(n) for n in given.split(",")]
        out |= dict.fromkeys(numbers, row)
    return out


def _one_order_run(name: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """G-14 or G-31: a market buy decided at session 0's close, then the case's sessions. Per
    session: its `blocked` event, its end event, the order's age once `close_mark` is done, its
    four quantities and status, the cash. The case's settings other than the age are the
    volume cap's, which the loop does not apply (#1087), and are all 1.0 or 1 so as not to bind."""
    case = yaml.safe_load((CASES / f"{name}.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    placed, capital = given["order"], given["capital_minor"]
    assert (placed["decision_session"], placed["side"], placed["type"], placed["at"],
            placed["tif"], given["costs"]) == (0, "buy", "market", "open", "gtc",
                                               {"profile": "none"})  # fmt: skip
    settings = given["settings"]
    assert (settings["max_participation"], settings["adv_min_obs"]) == (1.0, 1)
    config = SimConfig(max_age_sessions=settings.get("max_order_age_sessions", 20))
    bars = _sessions(given["bars"])
    state, last = AccountState.start(1, capital), math.nan
    rows = []
    for n in sorted(bars):
        bar = bars[n]
        price = {k: np.array([math.nan if bar.get(k) is None else float(bar[k])])
                 for k in ("open", "close")}  # fmt: skip
        last = last if math.isnan(price["close"][0]) else price["close"][0]
        weight = None
        if n == 0:  # the requested quantity at the decision's close
            weight = np.array([placed["requested_qty"] * last / capital])
        inputs = SessionInputs(n, price["open"], price["close"], np.array([last]),
                               np.ones(1, np.int64), 0, weight,
                               np.array([OBS[bar["obs_status"]]], np.int8))  # fmt: skip
        result = step_session(state, inputs, config)
        state = result.state
        said = [(e.kind, e.reason) for _, e in result.events]
        fills = [e for _, e in result.events if e.kind == "fill"]
        rows.append({
            "session": n,
            "event": next((f"blocked({r})" for k, r in said if k == "blocked"), None),
            "end": next((f"{k}({r})" for k, r in said if k in ("EXPIRED", "CANCELLED",
                                                                 "REJECTED")), None),
            "age_sessions": int(state.order_age_sessions[0]),
            "fill_qty": fills[0].qty if fills else (0 if n else None),
            "fill_price": fills[0].price if fills else None,
            **{f"{k}_qty": int(getattr(state, f"order_{k}_qty")[0])
               for k in ("filled", "cancelled", "remaining")},
            "status": Status(state.order_status[0]).name,
            "cash_minor": state.cash_minor,
        })  # fmt: skip
    assert int(state.order_requested_qty[0]) == placed["requested_qty"]
    return case, rows


def test_G14() -> None:  # noqa: N802 - plan T3.5a's name
    """G-14: an order through a 20-session halt is `blocked(halted)` in each, its age counted
    through the halt, and `EXPIRED(max_age)` at the 20th `close_mark`, after that session's
    `blocked` event; nothing of it fills when the name trades again (5.6.2, 5.6.3 (6))."""
    case, rows = _one_order_run("G-14")
    columns = ("session", "event", "end", "age_sessions", "filled_qty", "cancelled_qty",
               "remaining_qty", "status")  # fmt: skip
    assert [{k: row[k] for k in columns} for row in rows] == case["expected"]
    assert rows[-1]["cash_minor"] == case["input"]["capital_minor"]  # nothing filled


def test_G31() -> None:  # noqa: N802 - plan T3.5a's name
    """G-31: a traded bar whose open is null blocks the open buy, `blocked(no_open)`, not a
    fill at the previous close, and the order fills at the next session's open (5.6.4)."""
    case, rows = _one_order_run("G-31")
    columns = ("session", "event", "fill_qty", "fill_price", "filled_qty", "cancelled_qty",
               "remaining_qty", "status", "cash_minor")  # fmt: skip
    assert [{k: row[k] for k in columns} for row in rows] == case["expected"]


def test_G129_close_not_positive_blocks_the_close_sell() -> None:  # noqa: N802 - #901's name
    """G-129 (a): a market `at=close` sell due on a traded day whose close is 0.00 is
    `blocked(close_not_positive)` and the sell fills at day 4's close of 9.00. The 100 held are
    bought in this test at day 2's close of 10.00, decided at day 1's. Day 3's valuation price
    is given as the stale 10.00 (5.6.3 (6), which `_marks` computes and its own tests check), so
    the value row checks only that the block leaves the holding; the case's other rows of (a)
    are the read's and the first screen's."""
    case = yaml.safe_load((CASES / "G-129.yaml").read_text(encoding="utf-8"))
    part = case["input"]["a"]
    assert (part["holding"], part["order"]) == ({"qty": 100}, {
        "side": "sell", "type": "market", "at": "close", "tif": "gtc", "qty": 100,
        "due": "day 3"})  # fmt: skip
    closes = {b["day"]: b["close"] for b in part["bars"]}
    assert (closes, part["bars"][1]["obs_status"]) == ({2: 10.0, 3: 0.0, 4: 9.0}, "traded")
    config, one, traded = SimConfig(at=ExecutionAtPolicy.CLOSE), np.ones(1, np.int64), \
        np.zeros(1, np.int8)  # fmt: skip

    def day(n: int, close: float, mark: float, weight: float | None) -> SessionInputs:
        return SessionInputs(n, np.array([close]), np.array([close]), np.array([mark]), one, 2,
                             None if weight is None else np.array([weight]), traded)  # fmt: skip

    state = step_session(AccountState.start(1, 100_000), day(1, 10.0, 10.0, 1.0), config).state
    bought = step_session(state, day(2, closes[2], closes[2], 0.0), config)
    assert (bought.state.qty.tolist(), bought.state.cash_minor) == ([100], 0)
    assert bought.state.order_requested_qty.tolist()[-1] == part["order"]["qty"]
    blocked = step_session(bought.state, day(3, closes[3], closes[2], None), config)
    facts = {r["fact"]: r["value"] for r in case["expected"] if r["part"] == "a"}
    [event] = [e for p, e in blocked.events if p is Phase.CLOSE_FILL]
    assert f"{event.kind}({event.reason})" == facts["day_3_close_sell"]
    assert (event.qty, blocked.state.qty.tolist()) == (100, [100])  # carried over
    assert blocked.value_minor == facts["day_3_holding_value_minor"]  # the stale 10.00
    sold = step_session(blocked.state, day(4, closes[4], closes[4], None), config)
    [fill] = [e for p, e in sold.events if p is Phase.CLOSE_FILL]
    assert (fill.kind, fill.qty, fill.cash_minor) == (
        "fill", facts["day_4_close_sell_fill_qty"], facts["day_4_close_sell_proceeds_minor"],
    )  # fmt: skip
    assert (sold.state.qty.tolist(), sold.state.cash_minor) == ([0], 90_000)


def _pack_limit(market: str, day: dt.date) -> tuple[float, float]:
    """The KR pack's ratio for `market` on `day` and its `open_tolerance` (4.7): what a
    session's `PriceLimits.pack_ratio` and `kr_limit_tolerance`'s default hold."""
    pack = load_pack("KR")["price_limits"]
    table = files("nexusbt.resources").joinpath(pack["table"]).read_text(encoding="utf-8")
    [ratio] = [float(r["limit_ratio"]) for r in csv.DictReader(table.splitlines())
               if r["market"] == market and r["valid_from"] <= day.isoformat()
               and (not r["valid_to"] or day.isoformat() < r["valid_to"])]  # fmt: skip
    return ratio, float(pack["open_tolerance"])


def _limited(n: int, bar: dict[str, Any], row: dict[str, Any], pack_ratio: float) -> SessionInputs:
    """Session `n` of one KR name, traded, with `row`'s `tradability_daily` facts (null or
    `absent`: none) and no previous close to fall back to."""

    def cell(key: str) -> npt.NDArray[np.float64]:
        return np.array([math.nan if row.get(key) is None else float(row[key])])

    lock = {True: 1, False: 0, None: -1, "absent": -1}
    limits = c.PriceLimits(
        cell("up_limit_price"), cell("down_limit_price"), cell("price_limit_ratio"),
        cell("reference_price"), np.array([math.nan]), np.array([pack_ratio]),
        np.array([lock[row.get("locked_up")]], np.int8),
        np.array([lock[row.get("locked_down")]], np.int8),
        np.array([row.get("admin_status") == "liquidation_trading"]),
    )  # fmt: skip
    open_, close = np.array([float(bar["open"])]), np.array([float(bar["close"])])
    return replace(SessionInputs(n, open_, close, close, np.ones(1, np.int64), 0, None,
                                 np.zeros(1, np.int8)), limits=limits)  # fmt: skip


def _placed(orders: list[dict[str, Any]], held: int, capital: int) -> AccountState:
    """The case's orders, each due from session 1, given to execution directly as the cases
    say; `held` shares already held."""
    shares = np.array([held])
    state = replace(AccountState.start(1, capital), qty=shares, sellable_qty=shares)
    for order in orders:
        assert (order["type"], order["tif"]) == ("market", "gtc")
        state = o.add(state, instrument_idx=0, side=o.Side[order["side"].upper()],
                      requested_qty=order["requested_qty"], decision_price=10_000.0,
                      at=o.At[order["at"].upper()], eligible_from_session=1)  # fmt: skip
    return state


def _told(result: execution.StepResult, seq: int) -> dict[str, Any]:
    """What one session did to order `seq`: its block, its fill, what remains, its counts."""
    said = [e for _, e in result.events if e.order_seq == seq]
    fills = [e for e in said if e.kind == "fill"]
    blocked = [e.reason for e in said if e.kind == "blocked"]
    counted = [e.counted for e in said]
    return {"event": f"blocked({blocked[0]})" if blocked else None,
            "fill_qty": sum(f.qty for f in fills), "fill_price": fills[0].price if fills else None,
            "remaining_qty": int(result.state.order_remaining_qty[seq]),
            "proceeds_minor": sum(f.cash_minor for f in fills),
            "close_blocks": counted.count("limit_close_blocks"),
            "liquidation_fills": counted.count("liquidation_trading_fills")}  # fmt: skip


def test_G13() -> None:  # noqa: N802 - plan T3.5a's name
    """G-13: an open at the upper limit blocks the open buy, `locked_down` the close sell, each
    carried over and filled the next session; an open sell on the buy's bar fills. U and D come
    from the reference price and the pack's KOSPI ratio, and are on the grid without snapping.
    The case's session 0 is the volume cap's, which the loop does not apply (#1087)."""
    case = yaml.safe_load((CASES / "G-13.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    assert (given["costs"], given["settings"]["max_participation"]) == ({"profile": "none"}, 1.0)
    ratio, tol = _pack_limit(given["market"], dt.date.fromisoformat(given["sessions"]["1"]))
    assert (ratio, tol, SimConfig().kr_limit_tolerance) == (0.30, given["kr_limit_tolerance"],
                                                            tol)  # fmt: skip
    rows = []
    for part in ("a", "b", "c"):
        spec = given[part]
        bars = given["a"]["bars"][:1] if part == "c" else spec["bars"]
        state = _placed([spec["order"]], spec.get("holding", {}).get("qty", 0),
                        given["capital_minor"])  # fmt: skip
        for bar in bars:
            inputs = _limited(bar["session"], bar, bar, ratio)
            result = step_session(state, inputs, SimConfig())
            state, limits = result.state, inputs.limits
            assert limits is not None
            up, down = _step.limit_prices(
                limits.up_price, limits.down_price, limits.ratio, limits.reference,
                limits.previous_close, limits.pack_ratio, limits.liquidation_trading)  # fmt: skip
            told = _told(result, 0)
            rows.append({"part": part, "session": bar["session"], "up_limit": up[0],
                         "down_limit": down[0], **{k: told[k] for k in (
                             "event", "fill_qty", "fill_price", "remaining_qty")}})  # fmt: skip
    assert rows == case["expected"]


def test_G112() -> None:  # noqa: N802 - plan T3.5a's name
    """G-112: without `locked_up`, a close at U blocks the close buy and counts it in
    `limit_close_blocks`, while the open buy of the same bar fills; one tick under U the next
    session, the carried buy fills; a close at D blocks the close sell the same way."""
    case = yaml.safe_load((CASES / "G-112.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    row, name = given["tradability_daily"], given["instrument"]["market"]
    ratio, tol = _pack_limit(name, dt.date.fromisoformat(given["sessions"]["(a)"]))
    assert (ratio, tol, given["costs"]) == (0.30, given["kr_limit_tolerance"], {"profile": "none"})
    label = {(s, a): f"{s} at={a}" for s in ("buy", "sell") for a in ("open", "close")}
    run = {
        "a": _placed(given["a"]["orders"], 0, given["capital_minor"]),
        "c": _placed(given["c"]["orders"], given["c"]["holding"]["qty"], 0),
    }
    orders = {"a": given["a"]["orders"], "c": given["c"]["orders"]}
    rows = []
    for part, n, kept in (("a", 1, "a"), ("b", 2, "a"), ("c", 1, "c")):
        result = step_session(run[kept], _limited(n, given[part]["bar"], row, ratio), SimConfig())
        run[kept] = result.state
        for seq, order in enumerate(orders[kept]):
            told = _told(result, seq)
            if part == "b" and order["at"] == "open":
                continue  # filled in (a)
            rows.append({"part": part, "order": label[order["side"], order["at"]],
                         **{k: told[k] for k in ("event", "fill_qty", "fill_price",
                                                 "remaining_qty")},
                         "adds_to_limit_close_blocks": told["close_blocks"]})  # fmt: skip
    assert rows == case["expected"]


def test_G114() -> None:  # noqa: N802 - plan T3.5a's name
    """G-114: a session of liquidation trading has no U or D, so both sells fill and each is
    counted in `liquidation_trading_fills`; the same bar with `admin_status = normal` blocks
    both at D = 7,000. The case's volume cap does not bind (100 of 5,000) and is #1087's."""
    case = yaml.safe_load((CASES / "G-114.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    name, bar = given["instrument"]["market"], given["bar"]
    ratio, tol = _pack_limit(name, dt.date.fromisoformat(given["session"]))
    assert (ratio, tol, bar["obs_status"]) == (0.30, given["kr_limit_tolerance"], "traded")
    rows = []
    for status in given["variants"]["admin_status"]:
        row = given["tradability_daily"] | {"admin_status": status}
        state = _placed(given["orders"], given["holding"]["qty"], 0)
        result = step_session(state, _limited(1, bar, row, ratio), SimConfig())
        counted = 0
        for seq, order in enumerate(given["orders"]):
            told = _told(result, seq)
            counted += told["liquidation_fills"]
            rows.append({"admin_status": status, "order": f"sell at={order['at']}",
                         **{k: told[k] for k in ("event", "fill_qty", "fill_price",
                                                 "proceeds_minor")},
                         "liquidation_trading_fills": counted})  # fmt: skip
    assert rows == case["expected"]


def _capped_run(given: dict[str, Any], bars: list[dict[str, Any]],
                first: int) -> list[dict[str, Any]]:  # fmt: skip
    """A volume-cap case (5.6.6): its market buy, due from session `first`, through the feed
    (the ADV read from the bars before each session) and the loop; per session, the ADV, the
    cap of the case's own arithmetic, the events, the quantities and the cash."""
    settings, placed = given["settings"], given["order"]
    assert (placed["side"], placed["type"], placed["at"], placed["tif"], given["costs"]) == (
        "buy", "market", "open", "gtc", {"profile": "none"})  # fmt: skip
    by_session = _sessions(bars)
    numbers = sorted(by_session)
    days = tuple(dt.date(2020, 1, 1) + dt.timedelta(days=k) for k in range(len(numbers)))
    opens = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in days)
    cell = {k: np.array([[math.nan if by_session[n].get(k) is None else float(by_session[n][k])]
                         for n in numbers]) for k in ("open", "close", "volume")}  # fmt: skip
    for k in ("open", "close"):  # a traded bar without prices is at 10,000 (G-11)
        given_price = np.array([[OBS[by_session[n]["obs_status"]] == 0] for n in numbers])
        cell[k] = np.where(given_price & np.isnan(cell[k]), 10_000.0, cell[k])
    status = np.array([[OBS[by_session[n]["obs_status"]]] for n in numbers], np.int8)
    at = numbers.index(first)
    view = c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=days, ts_open=opens, first=at, instruments=(given["instrument_id"],),
        lot=np.ones(1, np.int64), open_price=cell["open"][at:], close_price=cell["close"][at:],
        obs_status=status[at:], halted_full_day=None, actions=lambda ts: c.ResolvedActions({}),
        volume=cell["volume"][at:], volume_before=cell["volume"][:at], status_before=status[:at],
    )  # fmt: skip
    config = SimConfig(max_participation=settings["max_participation"],
                       max_bar_participation=settings["max_bar_participation"],
                       adv_min_obs=settings["adv_min_obs"],
                       volume_cap=VolumeCapPolicy(settings.get("volume_cap", "session")),
                       )  # fmt: skip
    state = o.add(AccountState.start(1, given["capital_minor"]), instrument_idx=0,
                  side=o.Side.BUY, requested_qty=placed["requested_qty"],
                  decision_price=10_000.0, at=o.At.OPEN, eligible_from_session=at)  # fmt: skip
    feed, rows = execution._feed.Feed(view), []
    for t in range(at, len(numbers)):
        inputs = feed.inputs(t, state)
        result = step_session(state, inputs, config)
        feed.seen(result)
        state = result.state
        assert inputs.adv is not None
        assert inputs.adv_sessions is not None
        adv, volume = float(inputs.adv[0]), float(cell["volume"][t, 0])
        known = int(inputs.adv_sessions[0]) >= settings["adv_min_obs"]
        fills = [e for _, e in result.events if e.kind == "fill"]
        blocked = [e.reason for _, e in result.events if e.kind == "blocked"]
        rows.append({
            "session": numbers[t], "adv_sessions": int(inputs.adv_sessions[0]),
            "adv": adv if known else None,
            "cap": math.floor(min(settings["max_participation"] * adv,
                                  settings["max_bar_participation"] * volume)) if known else None,
            "event": f"blocked({blocked[0]})" if blocked else None,
            "capacity_bound_reason": fills[0].capacity_bound_reason if fills else None,
            "fill_qty": fills[0].qty if fills else 0,
            "fill_price": fills[0].price if fills else None,
            **{f"{k}_qty": int(getattr(state, f"order_{k}_qty")[0])
               for k in ("filled", "cancelled", "remaining")},
            "status": Status(state.order_status[0]).name, "cash_minor": state.cash_minor,
        })  # fmt: skip
    return rows


def _matches(case_rows: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    """The rows equal the case's in every column it gives but its own arithmetic's."""
    want = [{k: v for k, v in r.items() if k not in ("smaller_term", "line")} for r in case_rows]
    assert [{k: row[k] for k in w} for w, row in zip(want, rows, strict=True)] == want


def test_G10() -> None:  # noqa: N802 - plan T3.5b's name
    """G-10: 1,200 shares against the 5.6.6 defaults fill 500 (the ADV term), 300 (session 2's
    own volume) and the 400 left in session 3, whose cap of 482 is computed again from an ADV
    of 9,650 that holds session 2's low volume; each remainder carried over (INV-18)."""
    case = yaml.safe_load((CASES / "G-10.yaml").read_text(encoding="utf-8"))
    rows = _capped_run(case["input"], case["input"]["bars"], 1)
    _matches(case["expected"], rows)
    assert [r["capacity_bound_reason"] for r in rows] == ["adv", "bar_volume", None]


def test_G56_bar_volume_cap() -> None:  # noqa: N802 - plan T3.5b's name
    """G-56: a day of 2,000 shares lets 200 of a 50,000-share buy fill (`bar_volume`) and the
    49,800 carry over; the next ADV, 950,100, caps session 2 at 47,505 (`adv`). The contrast's
    full volume fills the whole order, a cap equal to the order binding nothing (5.6.6)."""
    given = (case := yaml.safe_load((CASES / "G-56.yaml").read_text(encoding="utf-8")))["input"]
    assert given["settings"]["volume_cap"] == "session"  # the default
    for line, part in given["lines"].items():
        expected = [r for r in case["expected"] if r["line"] == line]
        _matches(expected, _capped_run(given, part["bars"], 1)[: len(expected)])


def test_G56_under_the_prior_mode() -> None:  # noqa: N802 - the case's name
    """G-56's first session under `volume_cap = "prior"` (5.6.6, #1154): the cap keeps the ADV
    term alone, 0.05 x 1,000,000 = 50,000, so the day's 2,000 shares do not bind and the whole
    50,000 fill, the cap equal to the order binding nothing."""
    given = yaml.safe_load((CASES / "G-56.yaml").read_text(encoding="utf-8"))["input"]
    prior = given | {"settings": given["settings"] | {"volume_cap": "prior"}}
    first = _capped_run(prior, given["lines"]["carry_over"]["bars"], 1)[0]
    assert {k: first[k] for k in ("session", "adv", "fill_qty", "capacity_bound_reason",
                                  "filled_qty", "remaining_qty", "status", "cash_minor")} == {
        "session": 1, "adv": 1_000_000.0, "fill_qty": 50_000, "capacity_bound_reason": None,
        "filled_qty": 50_000, "remaining_qty": 0, "status": "FILLED", "cash_minor": 500_000_000,
    }  # fmt: skip


def test_G11() -> None:  # noqa: N802 - #1086's name
    """G-11: a new listing whose window holds nine sessions in session 11 (the halted one out,
    the no-trade one in at 0) is `blocked(capacity_unknown)` and carries over; with the tenth
    in session 12, ADV 9,000 caps it at 450 and the 100 fill (5.6.6)."""
    given = (case := yaml.safe_load((CASES / "G-11.yaml").read_text(encoding="utf-8")))["input"]
    assert given["order"]["decision_session"] == 10
    _matches(case["expected"], _capped_run(given, given["bars"], 11))


def _listing_run(given: dict[str, Any], adv_min_obs: int) -> list[dict[str, Any]]:
    """G-113 under one `adv_min_obs`: the name's two sessions through the feed and the loop,
    the first its listing session (`listed_on` with `listed_on_censored` false), with no
    reference price, no close before it and no session before it; per session, U and D,
    the order's event, `new_listing`, the fill and the run's `new_listing_blocks`."""
    bars, placed, name = given["bars"], given["order"], given["instrument"]
    first = dt.date.fromisoformat(name["first_listed"])
    ratio, tol = _pack_limit(name["market"], first)
    assert (ratio, tol, given["costs"]) == (0.30, given["kr_limit_tolerance"], {"profile": "none"})
    assert [b["obs_status"] for b in bars] == ["traded", "traded"]
    days = (first, first + dt.timedelta(days=1))
    cell = {k: np.array([[float(b[k])] for b in bars]) for k in ("open", "close", "volume")}
    nan = np.full((2, 1), np.nan)
    limits = c.PriceLimits(nan, nan, nan, nan, nan, np.full((2, 1), ratio),
                           np.full((2, 1), -1, np.int8), np.full((2, 1), -1, np.int8),
                           np.zeros((2, 1), np.bool_))  # fmt: skip
    view = c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=days, ts_open=tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC)
                                     for d in days),
        first=0, instruments=(name["id"],), lot=np.ones(1, np.int64), open_price=cell["open"],
        close_price=cell["close"], obs_status=np.zeros((2, 1), np.int8), halted_full_day=None,
        actions=lambda ts: c.ResolvedActions({}), volume=cell["volume"], price_limits=limits,
        listing_session=np.zeros(1, np.int64),
    )  # fmt: skip
    state = o.add(AccountState.start(1, given["capital_minor"]), instrument_idx=0,
                  side=o.Side[placed["side"].upper()], requested_qty=placed["requested_qty"],
                  decision_price=float(bars[0]["open"]), at=o.At[placed["at"].upper()],
                  eligible_from_session=0)  # fmt: skip
    feed, rows, blocks = execution._feed.Feed(view), [], 0
    for t in range(2):
        inputs = feed.inputs(t, state)
        result = step_session(state, inputs, SimConfig(adv_min_obs=adv_min_obs))
        feed.seen(result)
        state, got = result.state, inputs.limits
        assert got is not None
        up, down = _step.limit_prices(got.up_price, got.down_price, got.ratio, got.reference,
                                      got.previous_close, got.pack_ratio,
                                      got.liquidation_trading)  # fmt: skip
        said = [e for _, e in result.events if e.order_seq == 0]
        blocks += sum(e.kind == "blocked" and bool(e.new_listing) for e in said)
        assert len({e.new_listing for e in said}) == 1  # every event of the session alike
        told = _told(result, 0)
        rows.append({"adv_min_obs": adv_min_obs, "session": t + 1,
                     "up_limit": None if math.isnan(up[0]) else up[0],
                     "down_limit": None if math.isnan(down[0]) else down[0],
                     "event": told["event"], "new_listing": said[0].new_listing,
                     "fill_qty": told["fill_qty"], "fill_price": told["fill_price"],
                     "new_listing_blocks": blocks})  # fmt: skip
    return rows


def test_G113() -> None:  # noqa: N802 - plan T3.5b's case
    """G-113: a new listing's first session has no U or D, and its open buy is
    `blocked(capacity_unknown)` with `new_listing` true; the next session takes U and D from
    the first close, and the carried buy fills under `adv_min_obs = 1` or is blocked again
    under 10, `new_listing` false (#1087 Decisions, 4). `new_listing_blocks` counts the first
    session's block alone."""
    case = yaml.safe_load((CASES / "G-113.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    rows = [r for n in given["variants"]["adv_min_obs"] for r in _listing_run(given, n)]
    assert rows == case["expected"]


def _g59_rows(name: str, part: dict[str, Any], price: float) -> list[dict[str, Any]]:
    """One part of G-59: its decision's order intents and `order_suppressed` events, one row
    each, by instrument. A long-only part runs the session loop's decision; (e)'s short target,
    which the loop does not take before shorting is built, runs the same filter and legs the
    decision does (`_sizing.filtered`, `order_legs`)."""
    names = sorted({*part["holdings"], *part["targets"]})
    n, knobs = len(names), part["execution"]
    held = np.array([part["holdings"].get(k, 0) for k in names], np.int64)
    weight = np.array([part["targets"].get(k, 0.0) for k in names])
    prices, lot = np.full(n, float(price)), np.ones(n, np.int64)
    state = replace(AccountState.start(n, part["cash_minor"]), qty=held, sellable_qty=held.copy())
    value = part["cash_minor"] + int(held @ prices)
    target = _sizing.target_shares(weight, value, prices, lot, 0)
    if (weight < 0).any():
        goal, cut = _sizing.filtered(target, held, weight, value, prices, lot, 0,
                                     min_value=knobs.get("min_trade_value", 0.0))  # fmt: skip
        legs = _sizing.order_legs(goal, held)
        suppressed = [(i, f"order_suppressed({why})") for i, why in cut]
    else:
        config = SimConfig(min_trade_value=knobs.get("min_trade_value", 0.0),
                           rebalance_band=knobs.get("rebalance_band"),
                           band_mode=c.BandModePolicy(knobs.get("band_mode", "edge")))  # fmt: skip
        given = weight.copy()
        result = step_session(state, SessionInputs(1, prices, prices, prices, lot, 0, weight),
                              config)  # fmt: skip
        assert np.array_equal(weight, given)  # INV-08: the target is not changed
        s = result.state
        legs = [(int(s.order_instrument_idx[k]), o.Side(int(s.order_side[k])),
                 int(s.order_requested_qty[k])) for k in range(len(s.order_seq))]  # fmt: skip
        suppressed = [(e.instrument_idx, f"{e.kind}({e.reason})") for _, e in result.events
                      if e.kind == "order_suppressed" and e.instrument_idx is not None]  # fmt: skip
    rows: list[tuple[int, int, str | None, str | None]]
    rows = [(i, (qty if side in (o.Side.BUY, o.Side.BUY_TO_COVER) else -qty),
             side.name.lower(), None) for i, side, qty in legs]  # fmt: skip
    rows += [(i, 0, None, event) for i, event in suppressed]
    return [{"part": name, "instrument": names[i], "held_qty": int(held[i]),
             "target_weight": float(weight[i]), "target_qty": int(target[i]), "order_qty": qty,
             "side": side, "event": event}
            for i, qty, side, event in sorted(rows, key=lambda r: names[r[0]])]  # fmt: skip


def test_G59_small_trades_and_band() -> None:  # noqa: N802 - plan T3.25's name
    """G-59: with `rebalance_band` 0.05, holdings inside the band get no order,
    `order_suppressed(band)`, and those outside trade to the band's edge (`edge`) or to the
    target (`target`); with `min_trade_value` 300,000 a small rebalance is
    `order_suppressed(small)`, while a new entry, a full exit and a sign change are ordered as
    they are. The rows print, one per intent or suppression (`pytest -s`)."""
    case = yaml.safe_load((CASES / "G-59.yaml").read_text(encoding="utf-8"))
    given = case["input"]
    assert given["settings"] == {"cost_reserve_bps": 0}
    rows = [r for name, part in given["parts"].items()
            for r in _g59_rows(name, part, given["price"])]  # fmt: skip
    for row in rows:
        print(" | ".join(f"{k} {v}" for k, v in row.items()))
    assert rows == case["expected"]
