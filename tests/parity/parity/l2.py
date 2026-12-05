"""Spec 8.1's L2-a on zipline's side: month-end top-N equal weight on `Returns(21)`, zero costs,
over a copy of the package without the instruments left out (`parity.universe`). A decision
on D reads the pipeline of data to D - 1, sizes at D's close and fills at D + 1's close: the
preset's `information_lag_sessions = 1` and fill (5.6.15)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from zipline import api
from zipline.algorithm import TradingAlgorithm
from zipline.data import bundles
from zipline.data.data_portal import DataPortal
from zipline.finance.commission import PerShare
from zipline.finance.slippage import FixedSlippage
from zipline.finance.trading import SimulationParameters
from zipline.pipeline import Pipeline
from zipline.pipeline.factors import Returns
from zipline.pipeline.loaders import EquityPricingLoader
from zipline.utils.calendar_utils import get_calendar

from parity.bundle import BUNDLES, CALENDARS, reader
from parity.l1 import DOMAINS

TOP_N = 10
WINDOW = 21  # `Returns(21)` on both sides, as L1-a compares it
#: The run's capital in each market's currency, given to both engines
CAPITAL = {"KR": 100_000_000.0, "US": 100_000.0}
START = "2015-03-02"  # the window of `Returns(21)` before the first session is in the data


def subset(snapshot: Path, out: Path, drop: set[str], tool: Callable[..., str]) -> Path:
    """A copy of the package at `snapshot` in `out` without the rows of the instruments in
    `drop`, in every dataset that has `instrument_id`; `tool` runs `tds hash --write` in the
    engine's environment."""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(snapshot, out)
    manifest = json.loads((out / "tds.json").read_text(encoding="utf-8"))
    gone = pa.array(sorted(drop), pa.string())
    for entry in manifest["datasets"]:
        kept: set[str] = set()
        for file in entry["files"]:
            path = out / file["path"]
            table = pq.read_table(path)
            if "instrument_id" not in table.column_names:
                continue
            table = table.filter(pc.invert(pc.is_in(table["instrument_id"], gone)))
            pq.write_table(table, path)
            kept |= set(table["instrument_id"].to_pylist())
            file.update(rows=table.num_rows, bytes=path.stat().st_size)
        if kept and "instruments" in entry.get("coverage", {}):
            entry["coverage"]["instruments"] = len(kept)
    (out / "tds.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    tool("uv", "run", "--project", ".", "tds", "hash", str(out), "--write")
    return out


def _unscale_payouts(name: str) -> None:
    """The cash a scaled instrument's dividend pays, back at its own price: the bundle stores
    the amount divided by 10^n so that zipline's ratio `1 - D / close` is right at ingest, and
    `ScaledDailyBarReader` gives the prices back, so the payout is given back too."""
    bundle = BUNDLES[name]
    path = bundles.load(name).adjustment_reader.conn.execute("PRAGMA database_list").fetchone()[2]
    with sqlite3.connect(path) as conn:
        for iid, n in bundle.scales.items():
            conn.execute("UPDATE dividend_payouts SET amount = amount * ? WHERE sid = ?",
                         (10**n, bundle.sids[iid]))  # fmt: skip


def run_l2a(name: str, market: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The daily portfolio value and the fills of L2-a on the bundle `name`."""
    _unscale_payouts(name)
    data, bars, bundle = bundles.load(name), reader(name), BUNDLES[name]
    calendar = get_calendar(CALENDARS[market])
    loader = EquityPricingLoader.without_fx(bars, data.adjustment_reader)
    portal = DataPortal(
        data.asset_finder,
        calendar,
        bars.first_trading_day,
        equity_daily_reader=bars,
        adjustment_reader=data.adjustment_reader,
    )
    sessions = bars.sessions
    start = sessions[sessions >= pd.Timestamp(START)][0]
    params = SimulationParameters(start, sessions[-1], calendar, CAPITAL[market])

    def initialize(context: Any) -> None:
        api.attach_pipeline(Pipeline({"r": Returns(window_length=WINDOW)},
                                     domain=DOMAINS[market]), "l2a")  # fmt: skip
        api.set_slippage(us_equities=FixedSlippage(spread=0.0))  # the test's zero costs
        api.set_commission(us_equities=PerShare(cost=0.0, min_trade_cost=0.0))
        api.schedule_function(rebalance, api.date_rules.month_end())

    def rebalance(context: Any, _: Any) -> None:
        found = api.pipeline_output("l2a")["r"].dropna()
        top = sorted(found.index, key=lambda a: (-found[a], a.sid))[:TOP_N]  # ties: sid order
        for asset in context.portfolio.positions:
            if asset not in top:
                api.order_target_percent(asset, 0.0)
        for asset in top:
            api.order_target_percent(asset, 1.0 / TOP_N)

    algo = TradingAlgorithm(sim_params=params, data_portal=portal, trading_calendar=calendar,
                            initialize=initialize, get_pipeline_loader=lambda column: loader,
                            benchmark_returns=pd.Series(0.0, index=sessions))  # fmt: skip
    perf = algo.run()
    ids = {sid: iid for iid, sid in bundle.sids.items()}
    nav = pd.DataFrame({"session_date": perf.index.tz_localize(None).normalize(),
                        "nav": perf["portfolio_value"].to_numpy()})  # fmt: skip
    fills = pd.DataFrame([
        {"session_date": pd.Timestamp(t["dt"]).tz_localize(None).normalize(),
         "instrument_id": ids[t["sid"].sid], "qty": int(t["amount"]), "price": t["price"]}
        for day in perf["transactions"] for t in day
    ], columns=["session_date", "instrument_id", "qty", "price"])  # fmt: skip
    return nav, fills
