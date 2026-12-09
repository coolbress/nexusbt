"""The volume cap of 5.6.6 in the session loop: its share per instrument and physical direction,
the reason a fill carries, and what an order the cap holds back does next."""

from __future__ import annotations

import math

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import SessionInputs
from nexusbt.execution import SimConfig, _step, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side, Status, Tif

pytestmark = pytest.mark.unit
ONE = np.ones(1, np.int64)


def _cap(qty: list[int], side: list[Side], volume: float = 10_000.0, adv: float = 10_000.0,
         sessions: int = 20) -> tuple[list[int], list[int]]:  # fmt: skip
    """`_step.volume_cap` on one instrument at the defaults (0.05, 0.10, 10 sessions), the
    orders taken in the order given."""
    n = len(qty)
    took, why = _step.volume_cap(
        np.array(qty, np.int64), np.array(side, np.int8), np.zeros(n, np.int32),
        np.arange(n, dtype=np.int64), np.array([adv]), np.array([sessions], np.int64),
        np.array([volume]), ONE, 0.05, 0.10, 10,
    )  # fmt: skip
    return took.tolist(), why.tolist()


def test_the_cap_is_shared_per_direction_in_the_processing_order() -> None:
    # 5.6.6: 500 shares a session (0.05 x 10,000), shared by the buys and covers in the order
    # they are taken (5.6.3): 300 then 200 of the second's 400; a sale has its own 500.
    took, why = _cap([300, 400, 600], [Side.BUY, Side.BUY_TO_COVER, Side.SELL])
    assert (took, why) == ([300, 200, 500], [0, 1, 1])
    # The bar's term binds: 0.10 x 3,000 = 300 < 500, `bar_volume`; equal terms read `adv`.
    assert _cap([1_000], [Side.BUY], volume=3_000.0) == ([300], [2])
    assert _cap([1_000], [Side.BUY], volume=5_000.0) == ([500], [1])
    # An order within the cap, or equal to it, is not held back: reason 0 (#1087 Decisions, 3).
    assert _cap([500], [Side.BUY]) == ([500], [0])
    # Fewer than 10 ADV sessions, or a null volume on the session's bar: none fills, 3
    # (`capacity_unknown`; #1087 Decisions, 1).
    assert _cap([100], [Side.BUY], sessions=9) == ([0], [3])
    assert _cap([100], [Side.BUY], volume=math.nan) == ([0], [3])
    assert _step.CAP_REASONS == {1: "adv", 2: "bar_volume", 3: "capacity_unknown"}


def _buy(**more: Tif) -> AccountState:
    """A market buy of 1,200 at the open, due from session 1, with 100,000,000 won."""
    return o.add(AccountState.start(1, 100_000_000), instrument_idx=0, side=Side.BUY,
                 requested_qty=1_200, decision_price=10_000.0, eligible_from_session=1,
                 **more)  # fmt: skip


def _session(n: int, volume: float, weight: float | None = None) -> SessionInputs:
    price = np.array([10_000.0])
    target = None if weight is None else np.array([weight])
    return SessionInputs(n, price, price, price, ONE, 0, target, np.zeros(1, np.int8),
                         volume=np.array([volume]), adv=np.array([10_000.0]),
                         adv_sessions=np.array([20], np.int64))  # fmt: skip


def test_a_day_order_the_cap_holds_back_expires_at_the_session_end() -> None:
    # A `day` buy of 1,200 against a cap of 500 (5.6.6): 500 fill, the fill names `adv`, the
    # 700 left are `blocked(capacity)` and then `EXPIRED(day_end)` at that session's end, the
    # blocked event kept before it (5.6.2): 1,200 = 500 + 700 + 0.
    result = step_session(_buy(tif=Tif.DAY), _session(1, 10_000.0), SimConfig(tif="day"))
    said = [(e.kind, e.reason, e.qty) for _, e in result.events]
    assert said[-3:] == [("fill", None, 500), ("blocked", "capacity", 700),
                         ("EXPIRED", "day_end", 700)]  # fmt: skip
    fill = next(e for _, e in result.events if e.kind == "fill")
    assert fill.capacity_bound_reason == "adv"
    assert o.quantities(result.state, 0) == (1_200, 500, 700, 0)
    assert Status(result.state.order_status[0]) is Status.EXPIRED
    assert result.state.cash_minor == 100_000_000 - 5_000_000


def test_a_gtc_order_carries_the_rest_to_the_next_session() -> None:
    # The same buy, `gtc`: 700 carried over, `PARTIALLY_FILLED` (INV-18); 500 the next session
    # and 200, within the cap, with no reason.
    state, reasons = _buy(), []
    for n in (1, 2, 3):
        result = step_session(state, _session(n, 10_000.0), SimConfig())
        state = result.state
        reasons += [e.capacity_bound_reason for _, e in result.events if e.kind == "fill"]
    assert reasons == ["adv", "adv", None]
    assert o.quantities(state, 0) == (1_200, 1_200, 0, 0)
    # A session given no ADV is not capped: the run reads the volume and the feed gives it.
    price = np.array([10_000.0])
    plain = SessionInputs(1, price, price, price, ONE, 0, None, np.zeros(1, np.int8))
    assert o.quantities(step_session(_buy(), plain, SimConfig()).state, 0) == (1_200, 1_200, 0, 0)
