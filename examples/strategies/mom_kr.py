"""KR momentum, long only: at each month end, hold the 5 instruments with the highest 12-1
momentum at equal weights, among those whose 63-session average traded value is above
KRW 40 billion.

Run it in a folder that holds `examples/` and a `nexusbt.toml`, as `nexusbt init --demo` writes:
`nexusbt backtest examples/strategies/mom_kr.py`.

Why 5 names and KRW 40 billion: they are not a recommendation. The demo snapshot is synthetic
and has delistings whose exit value is estimated or unobserved, and until ticket T3.11 a held one
stops the run with E18 (spec 5.6.13). With these two values the run reaches the end of the
snapshot; many other choices, 10 names at this floor among them, stop. T3.11 builds the exit
values of estimated and unobserved delistings, and these two values are looked at again then.
The floor is in KRW because the currency form, `AverageTradedValue(63, ccy="USD")`, is not built
yet.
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
