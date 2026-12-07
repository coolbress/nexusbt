"""KR momentum, long only: at each month end, hold the 5 instruments with the highest 12-1
momentum at equal weights, among those whose 63-session average traded value is above
KRW 40 billion.

Run it in a folder that holds `examples/` and a `nexusbt.toml`, as `nexusbt init --demo` writes:
`nexusbt backtest examples/strategies/mom_kr.py`.

Why 5 names and KRW 40 billion: they are not a recommendation. The demo snapshot is synthetic
and has delistings whose exit value is estimated or unobserved, which the engine values by
`[delisting] policy` (spec 5.6.13). Under the default, `observed_then_policy`, a held unobserved
delisting with no `ret_policy` still stops the run with E13: the engine does not make up its
value. With these two values the run reaches the end of the snapshot; many other choices, 10
names at this floor among them, hold such a delisting and stop. To run them, choose
`policy = "lo"` (the low end of its range; with no range, the holding is lost) or
`policy = "hi"` (the high end; with no range, it keeps its last price) under `[delisting]` in
`nexusbt.toml`. The floor is in KRW because the
currency form, `AverageTradedValue(63, ccy="USD")`, is not built yet.
"""

import sys
from pathlib import Path

import nexusbt as nx
from nexusbt.factors import AverageTradedValue

# `examples/` on the import path, so that the factor is imported from its own file, not copied.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factors.momentum import momentum

n = nx.param(5)

strategy = nx.Strategy(
    # The liquidity floor is written out, not hidden in the universe (spec 3.6).
    universe=nx.universe("KR") & (AverageTradedValue(63) > 4e10),
    signal=momentum,
    rebalance=nx.monthly(),
    portfolio=nx.top(n),
)
