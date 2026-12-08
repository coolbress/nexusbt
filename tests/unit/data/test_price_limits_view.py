"""5.6.5's price-limit facts as the runner reads them (#1086): `data.market_view` on a synthetic
package (spec 4.8), `data._limits` on hand-written rows, and the E30 lines of
`data.tradability_warned`. Expected values are the package's own rows or written by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
import warnings
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.config.packs import load_pack
from nexusbt.data import (
    CapabilityRequest,
    DataConfig,
    market_view,
    open_snapshot,
    tradability_warned,
)
from nexusbt.data._limits import price_limits
from nexusbt.testing.synth import make_snapshot, read

pytestmark = pytest.mark.unit
BACKTEST = CapabilityRequest(frozenset({"backtest"}))
KR = load_pack("KR")
NAN = float("nan")


def test_view_reads_the_limit_facts_of_tradability_daily(tmp_path: Path) -> None:
    """Each cell's limit prices, ratio and reference are the package's row; `pct` from its
    `market_rules`, 0.30 for KOSPI and KOSDAQ in 2020; no cell lacks a limit, no E30."""
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 2, 28))  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root), required=BACKTEST)
    view = market_view(snapshot, "KR", dt.date(2020, 1, 6), dt.date(2020, 1, 31))
    limits = view.price_limits
    assert limits is not None
    assert limits.up_price.shape == view.open_price.shape
    rows = {(r["instrument_id"], r["session_date"]): r
            for r in read(root, "tradability_daily").to_pylist()}  # fmt: skip
    columns = {"up_price": "up_limit_price", "down_price": "down_limit_price",
               "ratio": "price_limit_ratio", "reference": "reference_price"}  # fmt: skip
    for k, day in enumerate(view.calendar[view.first : view.first + len(view.open_price)]):
        for j, name in enumerate(view.instruments):
            row = rows[name, day]
            for field, column in columns.items():
                given = NAN if row.get(column) is None else row[column]
                assert getattr(limits, field)[k, j] == pytest.approx(given, nan_ok=True)
    assert np.all(limits.pack_ratio == 0.30)
    assert np.isnan(limits.previous_close).all()  # the runner's to give
    assert view.no_limit == (0, 0)
    said: list[str] = []
    tradability_warned(snapshot, view, said)
    assert said == []


def test_no_tradability_daily_is_one_e30(tmp_path: Path) -> None:
    """5.6.5: a package without `tradability_daily` (the `tiny` preset writes none) blocks by
    `obs_status` alone, with no limit facts, and the run says so in one E30."""
    root = make_snapshot(tmp_path, preset="tiny", markets=("KR",))
    snapshot = open_snapshot(DataConfig(path=root), required=BACKTEST)
    sessions = snapshot.calendar("KR").dates.astype("datetime64[D]").tolist()
    view = market_view(snapshot, "KR", sessions[0], sessions[-1])
    assert (view.halted_full_day, view.price_limits) == (None, None)
    said: list[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        tradability_warned(snapshot, view, said)
    assert said == ["E30 no tradability_daily for KR: orders blocked by obs_status only; no"
                    " full-day halts or price limits applied"]  # fmt: skip
    [warned] = caught
    assert "add tradability_daily to the package (TDS 5.10)" in str(warned.message)


def _daily(**columns: list[object]) -> pa.Table:
    """`tradability_daily` rows of two names on 2024-06-03, as given."""
    day = dt.date(2024, 6, 3)
    return pa.table({"instrument_id": ["KR:A", "KR:B"], "session_date": [day, day], **columns})


def test_sources_after_the_daily_rows() -> None:
    """`market_rules`' `price_limit` rows come before the pack's table; a name whose venue the
    pack does not name has no `pct` and, with no limit price, is counted; liquidation trading
    and the lock flags are read as given, a null flag as absent (-1)."""
    ids, dates = ("KR:A", "KR:B"), np.array(["2024-06-03"], "datetime64[D]")
    names = pa.table({"instrument_id": list(ids), "venue_mic": ["XKOS", "XXXX"]})
    daily = _daily(reference_price=[10_000.0, 5_000.0], locked_up=[True, None],
                   admin_status=["liquidation_trading", "normal"])  # fmt: skip
    present = np.ones((1, 2), np.bool_)
    limits, unknown = price_limits(daily, None, names, ids, dates, present, "KR", KR)
    assert limits is not None
    assert limits.pack_ratio[0, 0] == 0.30  # XKOS: KOSDAQ's row from 2015-06-15
    assert np.isnan(limits.pack_ratio[0, 1])  # XXXX: no group
    assert (limits.locked_up.tolist(), limits.locked_down.tolist()) == ([[1, -1]], [[-1, -1]])
    assert limits.liquidation_trading.tolist() == [[True, False]]
    assert unknown == (1, 1)  # KR:B on its one session
    rules = pa.table({"rule_kind": ["price_limit", "tick_band"], "market": ["KR", "KR"],
                      "venue_group": ["KOSDAQ", "*"], "limit_ratio": [0.15, None],
                      "valid_from": [dt.date(2020, 1, 1)] * 2,
                      "valid_to": [None, None]})  # fmt: skip
    limits, _ = price_limits(daily, rules, names, ids, dates, present, "KR", KR)
    assert limits is not None
    assert limits.pack_ratio[0, 0] == 0.15
    # Rows of KOSPI alone, in a file with no `valid_to` column: a KOSDAQ name keeps the pack's
    # 0.30, cell by cell, and the KOSPI name takes the package's 0.15.
    both = pa.table({"instrument_id": list(ids), "venue_mic": ["XKOS", "XKRX"]})
    kospi = pa.table({"rule_kind": ["price_limit"], "market": ["KR"], "venue_group": ["KOSPI"],
                      "limit_ratio": [0.15], "valid_from": [dt.date(2020, 1, 1)]})  # fmt: skip
    limits, _ = price_limits(daily, kospi, both, ids, dates, present, "KR", KR)
    assert limits is not None
    assert limits.pack_ratio.tolist() == [[0.30, 0.15]]
    # A pack without `price_limits` (US), or no daily rows: no limit rule.
    assert price_limits(daily, None, names, ids, dates, present, "US", load_pack("US")) == (
        None, (0, 0))  # fmt: skip
    assert price_limits(None, None, names, ids, dates, present, "KR", KR) == (None, (0, 0))


def test_names_without_a_limit_are_one_e30(tmp_path: Path) -> None:
    """The cells with a bar and no limit by any source fill without limit rules, said in one
    E30 with their names and sessions."""
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 1, 31))  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root), required=BACKTEST)
    view = dataclasses.replace(market_view(snapshot, "KR", dt.date(2020, 1, 6),
                                           dt.date(2020, 1, 31)), no_limit=(2, 14))  # fmt: skip
    said: list[str] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tradability_warned(snapshot, view, said)
    assert said == ["E30 no price limit known for 2 KR instruments on 14 sessions: those fill"
                    " without limit rules"]  # fmt: skip
