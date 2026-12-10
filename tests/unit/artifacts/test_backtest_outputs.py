"""A saved backtest's canonical tables (5.9.1; T3.14a, #921): `orders.parquet` here. The
plan opens them with polars, which this project does not depend on; pyarrow reads the same
Parquet file."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import shutil
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
import nexusbt.contracts as c
from nexusbt import execution
from nexusbt.accounting import AccountState, _journal, bridge_of
from nexusbt.api import _run
from nexusbt.api._run import run_backtest
from nexusbt.api._tables import account_events_table, orders_table
from nexusbt.artifacts._tables import (
    ACCOUNT_EVENTS,
    ACCOUNT_EVENTS_KEY,
    DAILY,
    DAILY_KEY,
    ORDERS,
    ORDERS_KEY,
)
from nexusbt.contracts import Phase
from nexusbt.data._calendar import Calendar
from nexusbt.data._outputs import table_value_hash
from nexusbt.execution import SimResult, StepResult
from nexusbt.execution import _orders as o
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes
from uncapped import UNCAPPED, uncapped

pytestmark = pytest.mark.unit

SPEC = Path(__file__).parents[3] / "docs" / "spec" / "engine-spec-v3.4.md"
_LISTED = re.compile(r"^`orders\.parquet` canonical columns \[11\.6\]: `([^`]*)`", re.M)


def spec_columns() -> tuple[list[str], set[str]]:
    """5.9.1's columns of `orders.parquet`, in order, and the `event_kind` names it lists."""
    found = _LISTED.search(SPEC.read_text(encoding="utf-8"))
    assert found is not None
    names, kinds = [], set()
    for part in re.split(r",\s*(?![^()]*\))", found.group(1)):
        name, _, listed = part.strip().partition("(")
        names.append(name)
        if name == "event_kind":
            kinds = set(listed.rstrip(")").split("|"))
    return names, kinds


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A KR package of four names at 1,000 throughout and no corporate action."""
    root = make_snapshot(
        tmp_path_factory.mktemp("flat") / "data", preset="small", markets=("KR",), n_kr=4,
        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29),
    )  # fmt: skip
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for d in data["datasets"]:
        if d["name"] not in ("bars_1d", "corporate_actions"):
            continue
        for f in d["files"]:
            table = pq.read_table(part := root / f["path"])
            for column in {"open", "high", "low", "close"} & set(table.column_names):
                at = table.schema.get_field_index(column)
                price = pa.array([1000] * table.num_rows, table.schema.field(at).type)
                table = table.set_column(at, column, price)
            table = table.slice(0, 0) if d["name"] == "corporate_actions" else table
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


@pytest.fixture(scope="module")
def run(package: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A daily top-2 backtest of a week, saved; its folder."""
    return saved(package, tmp_path_factory.mktemp("project"))


def saved(package: Path, project: Path) -> Path:
    """A daily top-2 backtest of `package`'s week of 2019-01-07, saved in `project`, from a
    copy whose volume no order comes near (the volume cap is not what these tests read)."""
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (project / "nexusbt.toml").write_text(family, encoding="utf-8")
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(2))  # fmt: skip
    deep = shutil.copytree(package, project / "data")
    uncapped(deep)
    given: dict[str, dict[str, Any]] = {
        "defaults": {"start": "2019-01-07", "end": "2019-01-11"}, "data": {"path": str(deep)},
        "execution": UNCAPPED}  # fmt: skip
    with pytest.MonkeyPatch.context() as patch, warnings.catch_warnings():
        patch.chdir(project)  # its `runs/`
        patch.delenv("NEXUSBT_DATA_ROOT", raising=False)
        warnings.filterwarnings("ignore", message="DataProfileWarning")  # no data root: E30
        warnings.filterwarnings("ignore", message=".*no entry file")
        warnings.filterwarnings("ignore", message="(?s).*is not a KR session")
        saved = run_backtest(strategy, given, {}).path
        assert saved is not None
        return (project / saved).resolve()


def test_orders_schema(run: Path) -> None:
    """Done means of T3.14a: `orders.parquet` opens with 5.9.1's canonical columns, in their
    order; every order starts with `created` at its decision, its four quantities keep
    INV-18 on every row, and the manifest pins the table's value hash."""
    table = pq.read_table(run / "orders.parquet")
    names, kinds = spec_columns()
    assert table.column_names == names
    assert table.schema.equals(ORDERS)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    pinned = manifest["outputs"]["orders.parquet"]["value_sha256"]
    assert pinned == table_value_hash(table, ORDERS_KEY)
    rows = table.to_pylist()
    assert {r["event_kind"] for r in rows} <= kinds
    assert len({r["event_id"] for r in rows}) == len(rows)
    by_order: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_order.setdefault(r["order_id"], []).append(r)
    assert len(by_order) >= 2  # the first decision buys two names
    for events in by_order.values():
        first = events[0]
        assert (first["event_kind"], first["phase"], first["status"]) == (
            "created", "decision", "NEW")  # fmt: skip
        asked = first["requested_qty"]
        assert (first["filled_qty"], first["cancelled_qty"], first["remaining_qty"]) == (
            0, 0, asked)  # fmt: skip
        for r in events:
            assert r["requested_qty"] == (r["filled_qty"] + r["cancelled_qty"]
                                          + r["remaining_qty"])  # fmt: skip
            assert (r["decision_id"], r["instrument_id"]) == (
                first["decision_id"], first["instrument_id"])  # fmt: skip
            assert (r["sleeve_id"], r["currency"]) == ("KR", "KRW")


def test_a_fill_row_records_its_price_value_and_rule(run: Path) -> None:
    """5.6.4's fill record: the open's price at 1,000, the value in won, no cost booked yet
    (#841), `1d`, `open`, the arrival price the open, and no slippage where nothing moved."""
    fills = [r for r in pq.read_table(run / "orders.parquet").to_pylist()
             if r["event_kind"] == "fill"]  # fmt: skip
    assert fills
    for r in fills:
        assert r["fill_value_minor"] == r["fill_qty"] * 1000
        assert (r["fill_price"], r["arrival_price"], r["decision_price"]) == (1000.0,) * 3
        assert (r["fill_resolution"], r["fill_rule"], r["phase"]) == ("1d", "open", "open")
        assert (r["commission_minor"], r["cost_unrounded"]) == (0, 0.0)
        assert (r["slip_vs_decision_bps"], r["slip_vs_arrival_bps"]) == (0.0, 0.0)
        assert r["status"] in ("FILLED", "PARTIALLY_FILLED")


def test_ts_event_is_the_phases_time(run: Path, package: Path) -> None:
    """#921 Decisions, 8: `ts_open` at the start and the open, `decision_ts` at the decision,
    `ts_close` at the close, the expiry and the session's end."""
    data = json.loads((package / "tds.json").read_text(encoding="utf-8"))
    (sessions,) = (d for d in data["datasets"] if d["name"] == "calendar_sessions")
    calendar = pa.concat_tables(pq.read_table(package / f["path"]) for f in sessions["files"])
    times = {r["session_date"]: (r["ts_open"], r["ts_close"])
             for r in calendar.to_pylist() if r["calendar_id"] == "XKRX"}  # fmt: skip
    targets = pq.read_table(run / "targets.parquet").to_pylist()
    decided = {r["decision_id"]: r["decision_ts"] for r in targets}
    rows = pq.read_table(run / "orders.parquet").to_pylist()
    for r in rows:
        opened, closed = times[r["session_date"]]
        want = {"session_start": opened, "open": opened,
                "decision": decided[r["decision_id"]]}.get(r["phase"], closed)  # fmt: skip
        assert r["ts_event"] == want, r
    assert {r["phase"] for r in rows} >= {"session_start", "open", "decision"}


def test_a_decision_of_no_order_is_its_own_row() -> None:
    """#921 Decisions, 7: a ruined sleeve's decision, `order_suppressed(ruined)`, is a row of
    its decision with no order: no `order_id`, no instrument and no quantities. The session is
    made by hand, not by the loop, which places no order after a ruined decision: it checks
    the builder's order alone, a `created` row after the decision's other events."""
    days = (dt.date(2024, 1, 2), dt.date(2024, 1, 3))
    opens, closes, decided = ([dt.datetime(2024, 1, d.day, h, tzinfo=dt.UTC) for d in days]
                              for h in (0, 6, 7))  # fmt: skip
    view = c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0, calendar=days,
        ts_open=tuple(opens), first=0, instruments=("X",), lot=np.ones(1, np.int64),
        open_price=np.full((2, 1), 100.0), close_price=np.full((2, 1), 100.0),
        obs_status=np.zeros((2, 1), np.int8), halted_full_day=None,
        actions=lambda ts: c.ResolvedActions({}),
    )  # fmt: skip
    naive = [np.array([t.replace(tzinfo=None) for t in ts], "datetime64[us]")
             for ts in (opens, closes)]  # fmt: skip
    calendar = Calendar("KR", "KR-X", np.array(days, "datetime64[D]"), naive[0], naive[1],
                        np.arange(2), np.timedelta64(0, "s"))  # fmt: skip
    grid = c.DecisionGrid("KR", "KR-X", "KR_close", days[0], days[1], days, tuple(decided))
    ids = [f"KR:{d:%Y%m%d}:KR_close" for d in days]
    start = AccountState.start(1, 10_000)
    one = o.add(start, instrument_idx=0, side=o.Side.BUY, requested_qty=5,
                decision_price=100.0, eligible_from_session=1)  # fmt: skip
    two = o.add(one, instrument_idx=0, side=o.Side.BUY, requested_qty=3,
                decision_price=100.0, eligible_from_session=2)  # fmt: skip
    replaced = o.OrderEvent(0, "CANCELLED", "replaced", 5, o.Status.CANCELLED,
                            quantities=(5, 0, 5, 0), new_listing=False)  # fmt: skip
    skipped = o.OrderEvent(o.NO_ORDER, "order_suppressed", "ruined", 0, o.Status.CANCELLED)
    mark = np.full(1, 100.0)
    steps = (StepResult(one, (), (), 0, mark, None),
             StepResult(two, (), ((Phase.DECISION, replaced), (Phase.DECISION, skipped)),
                        0, mark, None))  # fmt: skip
    result = SimResult(two, (0, 1), steps, ("X",))
    rows = orders_table(result, view, calendar, grid, ids, start).to_pylist()
    told = [(r["session_date"].day, r["event_kind"], r["order_id"] is not None,
             r["requested_qty"], r["reason"]) for r in rows]  # fmt: skip
    assert told == [(2, "created", True, 5, None), (3, "status", True, 5, "replaced"),
                    (3, "order_suppressed", False, None, "ruined"),
                    (3, "created", True, 3, None)]  # fmt: skip
    told_of = [rows[2][k] for k in ("decision_id", "instrument_id", "ts_event", "status")]
    assert told_of == [ids[1], None, decided[1], None]
    assert rows[0]["order_id"] == rows[1]["order_id"] != rows[3]["order_id"]
    # `new_listing` (5.6.5): X's listing session is the first, so the order created there is
    # true and the second session's are false; the decision of no order leaves it empty.
    listed = dataclasses.replace(view, listing_session=np.zeros(1, np.int64))
    rows = orders_table(result, listed, calendar, grid, ids, start).to_pylist()
    assert [r["new_listing"] for r in rows] == [True, False, None, False]
    # 5.9.1: an intent of one name the filter did not make (5.6.7) names it.
    small = dataclasses.replace(skipped, reason="small", instrument_idx=0)
    one_name = (steps[0], dataclasses.replace(steps[1], events=((Phase.DECISION, small),)))
    rows = orders_table(dataclasses.replace(result, steps=one_name), view, calendar, grid, ids,
                        start).to_pylist()  # fmt: skip
    named = [(r["event_kind"], r["reason"], r["instrument_id"])
             for r in rows if r["order_id"] is None]  # fmt: skip
    assert named == [("order_suppressed", "small", "X")]
    # An order's event without it would be a null in the file: the write stops instead.
    unset = dataclasses.replace(replaced, new_listing=None)
    lacking = (steps[0], dataclasses.replace(steps[1], events=((Phase.DECISION, unset),)))
    with pytest.raises(AssertionError, match="an event 'CANCELLED' without new_listing"):
        orders_table(SimResult(two, (0, 1), lacking, ("X",)), view, calendar, grid, ids, start)


_EVENTS = re.compile(r"^`account_events\.parquet` canonical columns \(schema "
                     r"`nexusbt-events/1`\): `([^`]*)`", re.M)  # fmt: skip


def event_columns() -> tuple[list[str], set[str]]:
    """5.9.1's columns of `account_events.parquet`, in order, and the kinds it lists."""
    found = _EVENTS.search(SPEC.read_text(encoding="utf-8"))
    assert found is not None
    parts = [p.strip().partition("(") for p in re.split(r",\s*(?![^()]*\))", found.group(1))]
    kinds = next(listed for name, _, listed in parts if name == "kind")
    return [name for name, _, _ in parts], set(kinds.rstrip(")").split("|"))


def test_account_events_schema_v1(run: Path) -> None:
    """Done means of T3.14a: `account_events.parquet` opens with 5.9.1's canonical columns,
    in their order, under schema `nexusbt-events/1`; `seq` counts from 0 without a gap, the
    first row is the starting cash, each fill's cash is a row of its fill's chain in
    `orders.parquet`, and `cash_after_minor` adds up the rows that move cash."""
    table = pq.read_table(run / "account_events.parquet")
    names, kinds = event_columns()
    assert table.column_names == names
    assert table.schema.equals(ACCOUNT_EVENTS)
    assert table.schema.metadata == {b"schema": b"nexusbt-events/1"}
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    pinned = manifest["outputs"]["account_events.parquet"]["value_sha256"]
    assert pinned == table_value_hash(table, ACCOUNT_EVENTS_KEY)
    rows = table.to_pylist()
    assert {r["kind"] for r in rows} <= kinds
    assert [r["seq"] for r in rows] == list(range(len(rows)))
    assert len({r["event_id"] for r in rows}) == len(rows)
    assert (rows[0]["kind"], rows[0]["event_chain_id"]) == ("funding", None)
    fills = {r["event_id"]: r for r in pq.read_table(run / "orders.parquet").to_pylist()
             if r["event_kind"] == "fill"}  # fmt: skip
    paid = [r for r in rows if r["kind"] == "fill_cash"]
    assert sorted(r["event_chain_id"] for r in paid) == sorted(fills)
    for r in paid:  # the first decision buys: a debit of the fill's value
        f = fills[r["event_chain_id"]]
        assert (r["amount_minor"], r["ts_event"]) == (-f["fill_value_minor"], f["ts_event"])
    cash = 0
    for r in rows:
        cash += r["amount_minor"]  # this run's rows all move cash
        assert (r["cash_after_minor"], r["shortfall"]) == (cash, False)


def test_a_session_starts_rows_come_before_its_fills() -> None:
    """The order the account booked: the starting cash, then a session's start rows as the
    state kept them (a fraction's share change and its cash, of one chain, a receivable
    paid), then its fills; `cash_after_minor` adds the rows that move cash; a row's
    `ts_known` is null where its amount had no instant, a payment's that of its amount, and
    another row that moves cash knows its amount as it is booked."""
    days = (dt.date(2024, 1, 2), dt.date(2024, 1, 3))
    opens = [dt.datetime(2024, 1, d.day, tzinfo=dt.UTC) for d in days]
    view = c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0, calendar=days,
        ts_open=tuple(opens), first=0, instruments=("X",), lot=np.ones(1, np.int64),
        open_price=np.full((2, 1), 100.0), close_price=np.full((2, 1), 100.0),
        obs_status=np.zeros((2, 1), np.int8), halted_full_day=None,
        actions=lambda ts: c.ResolvedActions({}),
    )  # fmt: skip
    naive = np.array([t.replace(tzinfo=None) for t in opens], "datetime64[us]")
    calendar = Calendar("KR", "KR-X", np.array(days, "datetime64[D]"), naive, naive,
                        np.arange(2), np.timedelta64(0, "s"))  # fmt: skip
    start = AccountState.start(1, 10_000)
    state, _ = _journal.note(start, "share_change", "S", session=1, instrument_idx=0,
                             qty_delta=-95)  # fmt: skip
    state, _ = _journal.note(state, "cash_in_lieu", "S", session=1, instrument_idx=0,
                             amount_minor=500, unrounded=500.0)  # fmt: skip
    told_at = int(opens[0].timestamp() * 1e6)  # its amount known at Tuesday's start
    state, _ = _journal.note(state, "receivable_paid", "D", session=1, instrument_idx=0,
                             amount_minor=300, unrounded=300.0, ts_known=told_at)  # fmt: skip
    fill = {"event_id": "F", "event_kind": "fill", "session_date": days[1], "phase": "open",
            "ts_event": opens[1], "side": "sell", "instrument_id": "X", "fill_qty": 10,
            "fill_price": 100.0, "fill_value_minor": 1_000}  # fmt: skip
    orders = pa.Table.from_pylist([fill], schema=ORDERS)
    mark = np.full(1, 100.0)
    steps = (StepResult(start, (), (), 0, mark, None), StepResult(state, (), (), 0, mark, None))
    table = account_events_table(orders, SimResult(state, (0, 1), steps, ("X",)), view,
                                 calendar, "KR", start)  # fmt: skip
    told = [(r["seq"], r["session_date"].day, r["kind"], r["event_chain_id"], r["qty_delta"],
             r["amount_minor"], r["cash_after_minor"]) for r in table.to_pylist()]  # fmt: skip
    assert told == [(0, 2, "funding", None, 0, 10_000, 10_000),
                    (1, 3, "share_change", "S", -95, 0, 10_000),
                    (2, 3, "cash_in_lieu", "S", 0, 500, 10_500),
                    (3, 3, "receivable_paid", "D", 0, 300, 10_800),
                    (4, 3, "fill_cash", "F", 0, 1_000, 11_800)]  # fmt: skip
    known = table.column("ts_known").to_pylist()
    assert known == [opens[0], None, opens[1], opens[0], opens[1]]


_DAILY = re.compile(r"^  daily\.parquet +(.*?)\n +\(amount columns", re.M | re.S)
BRIDGE = [f"bridge_{n}" for n in ("price_pnl", "distributions", "action_corrections",
                                  "costs", "financing", "taxes", "external_flows", "fx",
                                  "rounding")]  # fmt: skip


def test_daily_has_financing_and_flow_bridge_columns(run: Path) -> None:
    """Done means of T3.14a: `daily.parquet` opens with 5.9.1's columns, in their order, the
    nine lines of the bridge among them; a backtest's `financing`, `taxes` and
    `external_flows` are there at 0; one row a session the metrics read, of the market in its
    currency (#921 Decisions, 11), `decision_value` at each decision's session."""
    table = pq.read_table(run / "daily.parquet")
    found = _DAILY.search(SPEC.read_text(encoding="utf-8"))
    assert found is not None
    names = [n.strip().partition("(")[0] for n in found.group(1).split(",")]
    assert table.column_names == names
    assert table.schema.equals(DAILY)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"]["daily.parquet"]["value_sha256"] == table_value_hash(
        table, DAILY_KEY)  # fmt: skip
    rows = table.to_pylist()
    days = [r["valuation_date"] for r in rows]
    assert days == sorted(set(days))
    assert days[0] == dt.date(2019, 1, 7)
    assert {(r["scope"], r["ccy"]) for r in rows} == {("KR", "KRW")}
    for r in rows:
        assert r["bridge_financing"] == r["bridge_taxes"] == r["bridge_external_flows"] == 0
        assert r["nav_economic"] == r["cash"] + r["positions_value"] + r["receivables"] \
            + r["unknown_entitlements"]  # fmt: skip
    # a daily rebalance: every session's decision runs, but the last session's (5.6.14)
    values = [r["decision_value"] for r in rows]
    assert values == [r["nav_decision"] for r in rows[:-1]] + [None]


@pytest.fixture(scope="module")
def acted(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The week's backtest on a package whose four names pay 10.5 won a share on Wednesday
    and split 2 for 1 on Thursday; its folder."""
    acts = (
        {"kind": "cash_dividend", "ex_date": "2019-01-09", "cash_per_share": 10.5},
        {"kind": "split", "ex_date": "2019-01-10", "ratio_new_per_old": 2.0},
    )
    events = [e | {"dataset": "corporate_actions", "instrument_id": f"KR:T0000{k}"}
              for k in range(1, 5) for e in acts]  # fmt: skip
    root = make_snapshot(tmp_path_factory.mktemp("acted") / "data", preset="small",
                         markets=("KR",), n_kr=4, start=dt.date(2019, 1, 1),
                         end=dt.date(2019, 3, 29), events=events)  # fmt: skip
    return saved(root, tmp_path_factory.mktemp("project"))


def test_pnl_bridge_closes(acted: Path) -> None:
    """Case 5 (#921 Decisions, 5): over a run with a dividend and a split, each day's nine
    lines sum to the change of `nav_economic`, the first day's from the capital; the dividend
    is in `distributions` on its ex-date. A cost is the test below: the loop books none yet."""
    rows = pq.read_table(acted / "daily.parquet").to_pylist()
    events = pq.read_table(acted / "account_events.parquet").to_pylist()
    before = events[0]["amount_minor"]  # the capital, `funding`: NAV before the first row
    for r in rows:
        assert sum(r[b] for b in BRIDGE) == r["nav_economic"] - before, r["valuation_date"]
        before = r["nav_economic"]
    acts = {(r["session_date"], r["kind"]) for r in events if r["kind"] != "fill_cash"}
    assert {(dt.date(2019, 1, 9), "dividend_entitlement"),
            (dt.date(2019, 1, 10), "share_change")} <= acts  # the run holds both  # fmt: skip
    paid = {r["valuation_date"]: r["bridge_distributions"] for r in rows}
    assert paid[dt.date(2019, 1, 9)] > 0
    assert {d for d, v in paid.items() if v} == {dt.date(2019, 1, 9)}


def test_each_line_is_rounded_from_its_own_rows() -> None:
    """Decisions 3 and 5: a cost row is in `costs`, a fill's cash in `price_pnl` with the
    positions' change; two dividends of half a cent, each booked as 1 cent, are
    `distributions` 1 and `rounding` 1, not `distributions` 2; a withholding is `taxes`."""
    rows = [("fill_cash", -1_000, -1_000.0), ("cost", -7, -6.6),
            ("dividend_entitlement", 1, 0.5), ("dividend_entitlement", 1, 0.5),
            ("dividend_tax", -15, -15.0), ("receivable_booked", 100, 100.0),
            ("share_change", 0, 0.0)]  # fmt: skip
    lines = bridge_of(1_050, rows)
    assert (lines.price_pnl, lines.costs, lines.distributions, lines.taxes,
            lines.rounding) == (50, -7, 1, -15, 1)  # fmt: skip
    assert lines.total == 50 - 7 + 2 - 15


def rebuilt(orders: pa.Table, events: pa.Table) -> dict[str, int]:
    """Each name's quantity from the two files alone (INV-16): its fills, signed by side, and
    the `qty_delta` of every `account_events` row, whatever its kind (a `share_change`, a
    delisting's `terminal_entitlement`); the names held, not those back at 0."""
    held: dict[str, int] = {}
    for r in orders.to_pylist():
        if r["event_kind"] == "fill":
            sign = 1 if r["side"] in ("buy", "buy_to_cover") else -1
            held[r[c.ID_COLUMN]] = held.get(r[c.ID_COLUMN], 0) + sign * r["fill_qty"]
    for r in events.to_pylist():
        if r["qty_delta"]:
            held[r[c.ID_COLUMN]] = held.get(r[c.ID_COLUMN], 0) + r["qty_delta"]
    return {name: qty for name, qty in held.items() if qty}


def saved_with_loop(package: Path, project: Path) -> tuple[Path, dict[str, int]]:
    """`saved`'s run, and the names the loop holds at its end, with their quantities."""
    ran: list[tuple[SimResult, c.MarketView]] = []
    real = execution.simulate  # what `_run` calls

    def kept(*args: Any, **kwargs: Any) -> SimResult:
        ran.append((real(*args, **kwargs), args[1]))
        return ran[-1][0]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_run, "simulate", kept)
        folder = saved(package, project)
    ((result, view),) = ran
    return folder, {n: int(q) for n, q in zip(view.instruments, result.state.qty, strict=True)
                    if q}  # fmt: skip


def test_positions_rebuild_through_a_held_delisting(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """#1045: a saved run that holds KR:T00001 into its delisting on 2019-01-10 writes a
    `terminal_entitlement` row whose `qty_delta` is the holding that leaves, and positions
    rebuilt from the two files equal the loop's."""
    gone = {"dataset": "delistings", "instrument_id": "KR:T00001", "exit_date": "2019-01-10",
            "exit_value_status": "observed", "ret_observed": -0.5,
            "ts_value_available": "2019-01-09T00:00:00+00:00"}  # fmt: skip
    root = make_snapshot(tmp_path_factory.mktemp("exit") / "data", preset="small",
                         markets=("KR",), n_kr=2, start=dt.date(2019, 1, 1),
                         end=dt.date(2019, 3, 29), events=[gone])  # fmt: skip
    folder, loop = saved_with_loop(root, tmp_path_factory.mktemp("project"))
    orders = pq.read_table(folder / "orders.parquet")
    events = pq.read_table(folder / "account_events.parquet")
    left = [r for r in events.to_pylist() if r["kind"] == "terminal_entitlement"]
    held = sum((1 if r["side"] == "buy" else -1) * r["fill_qty"] for r in orders.to_pylist()
               if r["event_kind"] == "fill" and r[c.ID_COLUMN] == "KR:T00001")  # fmt: skip
    assert [(r[c.ID_COLUMN], r["qty_delta"]) for r in left] == [("KR:T00001", -held)]
    assert held > 0
    assert "KR:T00001" not in loop
    assert rebuilt(orders, events) == loop


def test_positions_rebuild_from_orders_and_account_events(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Case 2: positions rebuilt from `orders.parquet` and `account_events.parquet` alone
    equal the loop's at the end of a run that holds its names through a 2-for-1 split, the
    split's shares a `share_change` row and not a fill."""
    split = [{"dataset": "corporate_actions", "instrument_id": f"KR:T0000{k}", "kind": "split",
              "ex_date": "2019-01-09", "ratio_new_per_old": 2.0} for k in range(1, 5)]  # fmt: skip
    root = make_snapshot(tmp_path_factory.mktemp("split") / "data", preset="small",
                         markets=("KR",), n_kr=4, start=dt.date(2019, 1, 1),
                         end=dt.date(2019, 3, 29), events=split)  # fmt: skip
    folder, loop = saved_with_loop(root, tmp_path_factory.mktemp("project"))
    events = pq.read_table(folder / "account_events.parquet")
    got = rebuilt(pq.read_table(folder / "orders.parquet"), events)
    assert got == loop
    changed = {r[c.ID_COLUMN] for r in events.to_pylist() if r["kind"] == "share_change"}
    assert changed  # a name was held through the split
    assert changed & set(loop)  # and is held at the end
    kinds = set(events.column("kind").to_pylist())
    assert kinds == {"funding", "fill_cash", "share_change"}  # the kinds this run holds


def test_a_delisting_s_row_takes_its_holding_out_of_the_rebuild() -> None:
    """Case 2's rebuild reads every kind's `qty_delta`: 100 shares bought, then delisted
    (`terminal_entitlement`, -100), are held no more; summing `share_change` alone would
    leave 100."""
    fill = {"event_id": "F", "event_kind": "fill", c.ID_COLUMN: "X", "side": "buy",
            "fill_qty": 100}  # fmt: skip
    gone = {"event_id": "E", "kind": "terminal_entitlement", c.ID_COLUMN: "X",
            "qty_delta": -100, "amount_minor": 90_000}  # fmt: skip
    kept = {"event_id": "S", "kind": "share_change", c.ID_COLUMN: "Y", "qty_delta": 30}
    orders = pa.Table.from_pylist([fill], schema=ORDERS)
    events = pa.Table.from_pylist([gone, kept], schema=ACCOUNT_EVENTS)
    assert rebuilt(orders, events) == {"Y": 30}
