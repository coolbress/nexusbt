"""Spec 5.6.1, 5.6.9, INV-01, INV-06: the account state in columns, money in integer minor
units, and a valuation that reads only what was known (T3.3, #910). Expected amounts are
written out by hand; the G-01 ones are that case's own (`tests/golden/cases/G-01.yaml`)."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest
import yaml

from nexusbt.accounting import AccountState, Event, FxView, Marks, Valuation, bridge, value
from nexusbt.accounting._checkpoint import dump, load
from nexusbt.accounting._state import book, round_minor
from nexusbt.contracts import Phase

pytestmark = pytest.mark.unit
D2 = dt.datetime(2020, 1, 2, 6, 30, tzinfo=dt.UTC)  # the XKRX close of 2020-01-02
D3 = dt.datetime(2020, 1, 3, 6, 30, tzinfo=dt.UTC)
TICK = dt.timedelta(microseconds=1)


def us(at: dt.datetime) -> int:
    return (at - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // TICK


def valued(state: AccountState, closes: list[tuple[int, float, dt.datetime]],
           asof: dt.datetime, minor_unit: int = 0) -> Valuation:  # fmt: skip
    """`state` at `asof`, given `closes` as (instrument, raw close, available at) rows."""
    idx, price, at = zip(*closes, strict=True)
    marks = Marks(np.array(idx, np.int32), np.array(price), np.array([us(t) for t in at]),
                  minor_unit)  # fmt: skip
    return value(state, marks, FxView(), asof=asof)


def test_columnar_state_checkpoint_arrow() -> None:
    # G-01 after the 2020-01-03 open: 990 shares bought at 10,000, 100,000 won of cash left.
    golden = Path(__file__).parents[2] / "golden" / "cases" / "G-01.yaml"
    case = yaml.safe_load(golden.read_text(encoding="utf-8"))
    opened, mark_0103, mark_0106 = case["expected"][1:]
    state = replace(
        AccountState.start(1, opened["cash_minor"]),
        qty=np.array([opened["qty"]]),
        sellable_qty=np.array([opened["qty"]]),
        avg_cost=np.array([float(opened["fill_price"])]),
        opened_session=np.array([1], np.int32),
        entitlement_event_chain_id=pa.array(["KR:T00001/2020-03-30/cash_dividend"]),
        entitlement_instrument_idx=np.array([0], np.int32),
        entitlement_qty=np.array([990]),
        entitlement_ts_terms_expected=np.array([us(D3)]),
        entitlement_amount_minor=np.array([0]),
        seq=2,
        state_version=7,
    )
    ipc, meta = dump(state, session=dt.date(2020, 1, 3), phase=Phase.OPEN, snapshot_ids=["s-1"])
    assert json.loads(meta) == {
        "schema": "nexusbt-checkpoint/1",
        "session": "2020-01-03",
        "phase": "open",
        "snapshot_ids": ["s-1"],
        "state_version": 7,
    }
    # Plain Arrow IPC of one row: any Arrow reader opens it.
    table = pa.ipc.open_file(ipc).read_all()
    assert table.num_rows == 1
    assert table.schema.field("qty").type == pa.list_(pa.int64())
    assert table.schema.field("receivable_kind").type == pa.list_(pa.int8())
    assert table.schema.field("cash_minor").type == pa.int64()
    restored = load(ipc)
    for name in AccountState.__slots__:
        was, now = getattr(state, name), getattr(restored, name)
        if isinstance(was, np.ndarray):
            assert now.dtype == was.dtype, name
            assert now.flags.writeable, name
            assert np.array_equal(now, was, equal_nan=was.dtype.kind == "f"), name
        else:
            assert now == was, name
    # The same valuation from the restored state: the case's two closes.
    closes = [(0, 10_100.0, D3), (0, 10_200.0, D3 + dt.timedelta(days=3))]
    for row, asof in ((mark_0103, D3), (mark_0106, D3 + dt.timedelta(days=3))):
        assert valued(restored, closes, asof).nav_economic == row["value_minor"]
        assert valued(state, closes, asof).nav_economic == row["value_minor"]


def test_money_is_integer_minor_units() -> None:
    # G-01 at the 2020-01-03 close: 990 shares x 10,100 won + 100,000 won of cash.
    kr = valued(replace(AccountState.start(1, 100_000), qty=np.array([990])),
                [(0, 10_100.0, D3)], D3)  # fmt: skip
    assert kr.position_minor.dtype == np.int64
    assert type(kr.decision_value) is int
    assert (kr.decision_value, kr.nav_economic) == (10_099_000, 10_099_000)
    # Dollars are booked in cents: 3 shares at 10.25 are 3,075, a short of 2 at 20.5 is -4,100.
    usd = valued(replace(AccountState.start(3, 0), qty=np.array([3, -2, 0])),
                 [(0, 10.25, D3), (1, 20.5, D3)], D3, minor_unit=2)  # fmt: skip
    assert usd.position_minor.tolist() == [3_075, -4_100, 0]
    assert usd.decision_value == -1_025
    # An entry moves cash by its whole amount; a debit beyond the cash is booked and flagged.
    assert book(100, 50) == (150, 0)
    assert book(100, -100) == (0, 0)
    assert book(100, -150) == (-50, 1)


def test_minor_unit_rounding_half_up() -> None:
    # Half-even would give 0, 2, 2 for the first three, and 0 and -2 for the two negatives.
    amounts = np.array([0.5, 1.5, 2.5, 2.49, -0.5, -2.5, 0.0])
    rounded = round_minor(amounts)
    assert rounded.dtype == np.int64
    assert rounded.tolist() == [1, 2, 3, 2, -1, -3, 0]
    # Once, on the entry (G-120 (c)): 3 shares x 0.4 won is 1 won, not 3 x round(0.4) = 0.
    assert round_minor(np.array([3 * 0.4])).tolist() == [1]
    # 1e-6 or less short of a half is the half (#910 Decisions): 1 share at 1.005 dollars is
    # 100.49999999999999 cents as a float64 and 101 cents booked; further below, it is not.
    assert 1.005 * 100 == 100.49999999999999
    short = np.array([1.005 * 100, -1.005 * 100, 100.4999995, 100.499998, 0.4999995])
    assert round_minor(short).tolist() == [101, -101, 101, 100, 1]
    # The same through a valuation, each holding on its own: 1.005, 3 x 1.005 and 0.285 dollars.
    held = valued(replace(AccountState.start(3, 0), qty=np.array([1, 3, 1])),
                  [(0, 1.005, D3), (1, 1.005, D3), (2, 0.285, D3)], D3, minor_unit=2)  # fmt: skip
    assert held.position_minor.tolist() == [101, 302, 29]
    # Per position, then added (5.6.9): two holdings of 12.5 cents are 13 + 13, not 25.
    pair = valued(replace(AccountState.start(2, 0), qty=np.array([1, 1])),
                  [(0, 0.125, D3), (1, 0.125, D3)], D3, minor_unit=2)  # fmt: skip
    assert pair.decision_value == 26
    # The bridge's price_pnl is the change of those rounded values (5.6.9, #910 Decisions): one
    # share from 0.124 to 0.125 dollars is 12 cents, then 13; the product, 0.1 cent, would be 0.
    one = replace(AccountState.start(1, 0), qty=np.array([1]))
    day = [(0, 0.124, D2), (0, 0.125, D3)]
    rows = bridge(valued(one, day, D2, minor_unit=2), valued(one, day, D3, minor_unit=2), [])
    assert (rows.price_pnl, rows.rounding, rows.total) == (1, 0, 1)
    with pytest.raises(NotImplementedError, match="the bridge rows of events"):
        bridge(valued(one, day, D2, minor_unit=2), valued(one, day, D3, minor_unit=2), [Event()])
    # Each money line from its events: a dividend of 50.00 withheld 7.70, corrected by -5.00.
    money = [Event("distributions", 5_000), Event("taxes", -770),
             Event("action_corrections", -500)]  # fmt: skip
    rows = bridge(valued(one, day, D2, minor_unit=2), valued(one, day, D3, minor_unit=2), money)
    assert (rows.distributions, rows.taxes, rows.action_corrections, rows.total) == (
        5_000, -770, -500, 3_731)  # fmt: skip


def test_decision_value_excludes_unknown_entitlements() -> None:
    # 1,000 of cash, 10 shares at 100, and a dividend entitlement whose amount (80, as known
    # after the fact) was not public: sizing sees 2,000, the report series 2,080.
    state = replace(
        AccountState.start(1, 1_000),
        qty=np.array([10]),
        entitlement_event_chain_id=pa.array(["KR:T00001/2020-01-03/cash_dividend"]),
        entitlement_instrument_idx=np.array([0], np.int32),
        entitlement_qty=np.array([10]),
        entitlement_ts_terms_expected=np.array([us(D3)]),
        entitlement_amount_minor=np.array([80]),
    )
    seen = valued(state, [(0, 100.0, D2)], D2)
    assert (seen.decision_value, seen.nav_economic) == (2_000, 2_080)


def test_decision_value_uses_only_known_values() -> None:
    # 10 shares and 1,000 of cash; the close of 110 and a receivable of 50 both become known at
    # D3. Until then the valuation reads the close of 100 and leaves the receivable out.
    state = replace(
        AccountState.start(2, 1_000),
        qty=np.array([10, 0]),
        receivable_kind=np.array([0], np.int8),
        receivable_instrument_idx=np.array([0], np.int32),
        receivable_amount_minor=np.array([50]),
        receivable_pay_session=np.array([5], np.int32),
        receivable_estimated=np.array([False]),
        receivable_ts_known=np.array([us(D3)]),
    )
    closes = [(0, 100.0, D2), (0, 110.0, D3)]
    for asof in (D2, D3 - TICK):
        before = valued(state, closes, asof)
        assert (before.decision_value, before.nav_economic) == (2_000, 2_050)
    after = valued(state, closes, D3)
    assert (after.decision_value, after.nav_economic) == (2_150, 2_150)
    # A later session without a close leaves the last valid one, 110.
    halted = valued(state, [*closes, (0, float("nan"), D3 + TICK)], D3 + TICK)
    assert halted.decision_value == 2_150
    # Nor is a close of infinity a price, and the rows need not come oldest first.
    assert valued(state, [(0, float("inf"), D3 + TICK), *closes], D3 + TICK).decision_value == 2_150
    assert valued(state, closes[::-1], D3).decision_value == 2_150
    with pytest.raises(RuntimeError, match="no close available at 2020-01-02T06:29:59"):
        valued(state, closes, D2 - TICK)
