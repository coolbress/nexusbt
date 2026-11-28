"""Print a one-factor strategy and its decision dates over 2019, monthly and daily.

Run it: `uv run python examples/dev/show_strategy.py`. It writes a synthetic package (spec 4.8)
of KR to a temporary folder, with a calendar that runs into 2020 so that the last session of
December 2019 is settled (spec 3.7), and shows T3.2a's "Done means":

1. the strategy as a value: its name (this file's), its param `N` and its structural hash;
2. the 12 decision sessions of `nx.monthly()` in 2019;
3. the decision sessions of `nx.daily()` in 2019, every session, a line per month.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from itertools import groupby
from pathlib import Path

import nexusbt as nx
from nexusbt.data import DataConfig, decision_grid, open_snapshot
from nexusbt.factors import Returns
from nexusbt.testing.synth import make_snapshot

N = nx.param(10, grid=(5, 10, 20))


def strategy(rebalance: nx.Schedule) -> nx.Strategy:
    """The top `N` of 126-session momentum among the instruments with a close."""
    return nx.Strategy(universe=nx.Price.close.latest > 0, signal=Returns(126),
                       rebalance=rebalance, portfolio=nx.top(N))  # fmt: skip


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = make_snapshot(Path(folder) / "snapshot", preset="small", markets=("KR",), n_kr=2,
                             start=dt.date(2018, 12, 3), end=dt.date(2020, 1, 31))  # fmt: skip
        snapshot = open_snapshot(DataConfig(path=path))
        monthly, daily = strategy(nx.monthly()), strategy(nx.daily())
        params = ", ".join(f"{name} = {p.default}" for name, p in monthly.params.items())
        print(f"strategy {monthly.name}: params {params}")
        print(f"graph_hash monthly {monthly.graph_hash[:12]}, daily {daily.graph_hash[:12]}")
        print()
        grid = decision_grid(snapshot, monthly.rebalance, "2019-01-02", "2019-12-30")
        print(f"monthly(): {len(grid.session_dates)} decisions in 2019")
        print("  " + " ".join(map(str, grid.session_dates[:6])))
        print("  " + " ".join(map(str, grid.session_dates[6:])))
        print()
        grid = decision_grid(snapshot, daily.rebalance, "2019-01-02", "2019-12-30")
        print(f"daily(): {len(grid.session_dates)} decisions in 2019")
        for month, days in groupby(grid.session_dates, lambda d: f"{d:%Y-%m}"):
            print(f"  {month}: " + " ".join(f"{d:%d}" for d in days))


if __name__ == "__main__":
    main()
