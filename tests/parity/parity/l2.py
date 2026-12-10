"""Spec 8.1's L2-a on zipline's side: month-end top-N equal weight on `Returns(21)`, zero costs,
over a copy of the package without the instruments left out (`parity.universe`); L2-b is the
same run with the preset's costs and its same-bar volume cap (5.6.15). A decision
on D reads the pipeline of data to D - 1, sizes at D's close and fills at D + 1's close: the
preset's `information_lag_sessions = 1` and fill (5.6.15)."""

from __future__ import annotations

import json
import math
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
from zipline.finance.ledger import Ledger
from zipline.finance.position import Position
from zipline.finance.slippage import FixedBasisPointsSlippage, FixedSlippage
from zipline.finance.trading import SimulationParameters
from zipline.pipeline import Pipeline
from zipline.pipeline.factors import Returns
from zipline.pipeline.loaders import EquityPricingLoader
from zipline.utils.calendar_utils import get_calendar

from parity.bundle import BUNDLES, CALENDARS, reader
from parity.l1 import DOMAINS

TOP_N = 10
#: Each L2 case's N: L2-c takes more than any universe holds, so it holds every instrument
#: through its splits, cash dividends and delisting
TOP = {"a": TOP_N, "b": TOP_N, "c": 100_000}
#: The L2 cases run with the preset's costs: slippage 5 bp with the same-bar cap at 10% of the
#: bar's volume, and a commission of 0.001 a share with no minimum (5.6.15; the L2-b row)
COSTS = {"b"}
SLIPPAGE_BPS, VOLUME_LIMIT, PER_SHARE = 5.0, 0.1, 0.001
#: Each market's currency's minor unit, as 10^-n: won 0, dollars 2 (the engine's `minor_unit`)
MINOR = {"KR": 0, "US": 2}
#: The engine's `round_minor`: a value this close below a half, in minor units, is the half
HALF_TOLERANCE = 1e-6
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


#: Each fraction of a share a split left and the cash it was settled with, in the run
FRACTIONS: list[dict[str, Any]] = []


def handle_split(self: Position, asset: Any, ratio: float) -> float:
    """zipline 3.2.1's `Position.handle_split` with one change: the fraction is paid at the
    previous close in the new shares' terms, `frac·prev_close_raw/rho` (5.6.10), not at the
    cost basis (#924 Decisions, 10). The rest is zipline's own."""
    raw = self.amount / float(ratio)
    full = float(math.trunc(raw))
    fraction = raw - full
    self.cost_basis = round(self.cost_basis * ratio, 2)
    held, self.amount = self.amount, full
    cash = round(float(fraction * self.last_sale_price * ratio), 2)
    if fraction:
        FRACTIONS.append({"instrument_id": asset.symbol, "held": int(held), "ratio": ratio,
                          "prev_close": self.last_sale_price, "cash": cash})  # fmt: skip
    return cash


def round_minor(amount: float, minor: int) -> float:
    """`amount` rounded once to the minor unit `10^-minor`, half away from zero, a value
    `HALF_TOLERANCE` or less short of a half taken as the half: the rule of the engine's
    `accounting._state.round_minor`, which a `zipline` preset run uses for each fill's amount
    and each cost component (5.6.1; the preset's `money_rounding_rules = half_up`)."""
    scale = 10.0**minor
    size = abs(amount) * scale
    whole = math.floor(size)
    up = size - whole >= 0.5 - HALF_TOLERANCE
    return math.copysign(whole + up, amount) / scale


def _cash_flow_in(minor: int) -> Callable[[Ledger, float], None]:
    """zipline 3.2.1's `Ledger._cash_flow`, the one place all its cash passes, with the amount
    rounded to the minor unit first (`round_minor`; #1090 Decisions, 1). The rest is
    zipline's own."""

    def cash_flow(self: Ledger, amount: float) -> None:
        amount = round_minor(amount, minor)
        self._dirty_portfolio = True
        p = self._portfolio
        p.cash_flow += amount
        p.cash += amount

    return cash_flow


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


Found = tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]


def capped(orders: pd.Series, ids: dict[int, str]) -> pd.DataFrame:
    """Each session an order filled in part and stayed open, the rest carried over: under
    `FixedBasisPointsSlippage` only its volume limit does that, as a zero-volume bar fills none.
    `orders` is the run's daily `orders` column, each order as it stood at that session's end."""
    before: dict[str, float] = {}
    rows = []
    for day, found in orders.items():
        for o in found:
            filled, was = o["filled"], before.get(o["id"], 0)
            before[o["id"]] = filled
            if filled != was and filled != o["amount"]:
                rows.append({"session_date": day.tz_localize(None).normalize(),
                             "instrument_id": ids[o["sid"].sid], "filled": int(filled - was),
                             "left": int(o["amount"] - filled)})  # fmt: skip
    return pd.DataFrame(rows, columns=["session_date", "instrument_id", "filled", "left"])


def run_l2a(name: str, market: str, top_n: int = TOP_N, costs: bool = False) -> Found:
    """The daily portfolio value and cash, the fills, the daily holdings, the fractions
    settled and the orders the volume limit carried over (`capped`) of L2-a on the bundle
    `name`: the top `top_n` at 1/k each of the k taken, as the engine's `nx.top` (3.7); L2-c is
    the same run with `top_n` above the universe, so it holds every instrument, and L2-b the
    same run with `costs`, the preset's."""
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
        if costs:  # the preset's (5.6.15)
            api.set_slippage(us_equities=FixedBasisPointsSlippage(
                basis_points=SLIPPAGE_BPS, volume_limit=VOLUME_LIMIT))  # fmt: skip
            api.set_commission(us_equities=PerShare(cost=PER_SHARE, min_trade_cost=0.0))
        else:  # the test's zero costs
            api.set_slippage(us_equities=FixedSlippage(spread=0.0))
            api.set_commission(us_equities=PerShare(cost=0.0, min_trade_cost=0.0))
        api.schedule_function(rebalance, api.date_rules.month_end())

    def rebalance(context: Any, _: Any) -> None:
        found = api.pipeline_output("l2a")["r"].dropna()
        top = sorted(found.index, key=lambda a: (-found[a], a.sid))[:top_n]  # ties: sid order
        for asset in context.portfolio.positions:
            if asset not in top:
                api.order_target_percent(asset, 0.0)
        for asset in top:
            api.order_target_percent(asset, 1.0 / len(top))

    algo = TradingAlgorithm(sim_params=params, data_portal=portal, trading_calendar=calendar,
                            initialize=initialize, get_pipeline_loader=lambda column: loader,
                            benchmark_returns=pd.Series(0.0, index=sessions))  # fmt: skip
    zipline_own, Position.handle_split = Position.handle_split, handle_split
    own_cash_flow = Ledger._cash_flow
    if costs:  # cash in the minor unit, as the engine books it (#1090 Decisions, 1)
        Ledger._cash_flow = _cash_flow_in(MINOR[market])
    FRACTIONS.clear()
    try:
        perf = algo.run()
    finally:
        Position.handle_split = zipline_own
        Ledger._cash_flow = own_cash_flow
    ids = {sid: iid for iid, sid in bundle.sids.items()}
    nav = pd.DataFrame({"session_date": perf.index.tz_localize(None).normalize(),
                        "nav": perf["portfolio_value"].to_numpy(),
                        "cash": perf["ending_cash"].to_numpy()})  # fmt: skip
    fills = pd.DataFrame([
        {"session_date": pd.Timestamp(t["dt"]).tz_localize(None).normalize(),
         "instrument_id": ids[t["sid"].sid], "qty": int(t["amount"]), "price": t["price"]}
        for day in perf["transactions"] for t in day
    ], columns=["session_date", "instrument_id", "qty", "price"])  # fmt: skip
    held = pd.DataFrame([
        {"session_date": day.tz_localize(None).normalize(), "instrument_id": ids[p["sid"].sid],
         "qty": int(p["amount"])}
        for day, positions in perf["positions"].items() for p in positions
    ], columns=["session_date", "instrument_id", "qty"])  # fmt: skip
    fractions = pd.DataFrame(FRACTIONS, columns=["instrument_id", "held", "ratio", "prev_close",
                                                 "cash"])  # fmt: skip
    return nav, fills, held, fractions, capped(perf["orders"], ids)
