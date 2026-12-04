"""12-1 momentum: the total return from 252 sessions ago to 21 sessions ago (spec 3.4, A-32).

The most recent 21 sessions are left out, so a month's own rise or fall is not in the score.
`examples/strategies/mom_kr.py` imports this factor and ranks on it.
"""

from nexusbt.factors import Returns

momentum = Returns(232).shift(21)
