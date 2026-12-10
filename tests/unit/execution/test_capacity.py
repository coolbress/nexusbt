"""5.6.6's volume cap in the loop: its shares, a fill's reason, what a held-back order does."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.api import _orders
from nexusbt.contracts import SessionInputs, VolumeCapPolicy
from nexusbt.execution import SimConfig, SimResult, _step, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side, Status, Tif

pytestmark = pytest.mark.unit
ONE = np.ones(1, np.int64)


def _cap(
    qty: list[int],
    side: list[Side],
    volume: float = 10_000.0,
    adv: float = 10_000.0,
    sessions: int = 20,
    lot: int = 1,
    prior: bool = False,
) -> tuple[list[int], list[int]]:
    """`_step.volume_cap` on one instrument at the defaults (0.05, 0.10, 10 sessions), the
    orders taken in the order given; `prior`: `volume_cap = "prior"`."""
    n = len(qty)
    took, why = _step.volume_cap(
        np.array(qty, np.int64), np.array(side, np.int8), np.zeros(n, np.int32),
        np.arange(n, dtype=np.int64), np.array([adv]), np.array([sessions], np.int64),
        np.array([volume]), np.array([lot], np.int64), 0.05, 0.10, 10,
        np.array([math.nan]), 0.10,  # no opening auction's volume (#1154)
        _step.PRIOR_CAP if prior else _step.SESSION_CAP,
    )  # fmt: skip
    return took.tolist(), why.tolist()


def test_the_prior_mode_keeps_the_adv_term_alone() -> None:
    # `volume_cap = "prior"` (5.6.6): `floor_lot(0.05 x ADV)`, data before the fill session
    # alone. The session's 3,000 shares, whose 0.10 would hold the buy to 300, do not bind: 500
    # fill, `adv`.
    assert _cap([1_000], [Side.BUY], volume=3_000.0, prior=True) == ([500], [1])


def test_the_prior_mode_caps_a_session_whose_volume_is_null() -> None:
    # 5.6.6's comparison mode (the owner, 2026-12-10, #1154): `"prior"` does not read the fill
    # session's volume, so a null cell with a known ADV is still capped at 0.05 x 10,000 = 500,
    # not `blocked(capacity_unknown)`; under `"session"` the same session is blocked.
    prior = SimConfig(volume_cap=VolumeCapPolicy.PRIOR)
    result = step_session(_buy(), _session(1, math.nan), prior)
    said = [(e.kind, e.reason, e.qty, e.capacity_bound_reason) for _, e in result.events]
    assert said[-2:] == [("fill", None, 500, "adv"), ("blocked", "capacity", 700, None)]
    blocked = step_session(_buy(), _session(1, math.nan), SimConfig())
    assert [(e.kind, e.reason) for _, e in blocked.events][-1] == ("blocked", "capacity_unknown")
    # An unknown ADV (9 sessions, fewer than `adv_min_obs` 10) is `capacity_unknown` in both.
    for mode in (True, False):
        assert _cap([100], [Side.BUY], sessions=9, prior=mode) == ([0], [3])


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
    # floor_lot: 0.05 x 9,650 = 482.5 shares in lots of 100 is a cap of 400.
    assert _cap([1_000], [Side.BUY], adv=9_650.0, lot=100) == ([400], [1])


def _buy(cash: int = 100_000_000, **more: Tif) -> AccountState:
    """A market buy of 1,200 at the open, due from session 1, with `cash` won."""
    return o.add(AccountState.start(1, cash), instrument_idx=0, side=Side.BUY,
                 requested_qty=1_200, decision_price=10_000.0, eligible_from_session=1,
                 **more)  # fmt: skip


def _session(n: int, volume: float) -> SessionInputs:
    price = np.array([10_000.0])
    return SessionInputs(n, price, price, price, ONE, 0, None, np.zeros(1, np.int8),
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


def test_a_sale_the_cap_and_the_sellable_quantity_both_hold_back() -> None:
    # A sale of 1,000 against a cap of 500, 300 of the 1,000 held sellable: 300 fill, and the
    # 700 carried over are one `blocked(capacity)`, the table's order of 5.6.2 (#1087
    # Decisions, 7). The sellable quantity, not the cap, bound the 300: the fill's
    # `capacity_bound_reason` is null (5.6.6; Decisions, 3).
    held = np.array([1_000], np.int64)
    start = replace(AccountState.start(1, 0), qty=held, sellable_qty=np.array([300], np.int64))
    state = o.add(start, instrument_idx=0, side=Side.SELL, requested_qty=1_000,
                  decision_price=10_000.0, eligible_from_session=1)  # fmt: skip
    result = step_session(state, _session(1, 10_000.0), SimConfig())
    said = [(e.kind, e.reason, e.qty, e.capacity_bound_reason) for _, e in result.events]
    assert said[-2:] == [("fill", None, 300, None), ("blocked", "capacity", 700, None)]
    assert o.quantities(result.state, 0) == (1_000, 300, 0, 700)
    # A buy the cap takes to 500 and the cash to 400: the 100 cancelled for the cash end
    # the session's reason (5.6.2), the 700 above the cap carry over; the fill's reason is
    # null, the cash having bound it.
    result = step_session(_buy(4_000_000), _session(1, 10_000.0), SimConfig())
    said = [(e.kind, e.reason, e.qty, e.capacity_bound_reason) for _, e in result.events]
    assert said[-2:] == [("fill", None, 400, None), ("qty_cancelled", "insufficient_cash", 100,
                                                       None)]  # fmt: skip
    assert o.quantities(result.state, 0) == (1_200, 400, 100, 700)


def test_orders_at_the_open_and_the_close_in_one_session_stop() -> None:
    # One cap a session (5.6.6) across the two fill phases is not built: such a session stops.
    both = o.add(_buy(), instrument_idx=0, side=Side.BUY, requested_qty=100,
                 decision_price=10_000.0, at=o.At.CLOSE, eligible_from_session=1)  # fmt: skip
    with pytest.raises(NotImplementedError, match="share one volume cap"):
        step_session(both, _session(1, 10_000.0), SimConfig())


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


def test_bar_volume_bound_counted() -> None:
    # The orders line's `ψ-bound fills {b}/{n}` (3.9, 5.6.6): of the buy's three fills, the
    # first is held to 0.10 x 3,000 = 300 by the session's own volume (`bar_volume`), the
    # second to 0.05 x 10,000 = 500 by the ADV, and the 400 left are not held: 1 of 3.
    state, steps = _buy(), []
    for n, volume in ((1, 3_000.0), (2, 10_000.0), (3, 10_000.0)):
        steps.append(result := step_session(state, _session(n, volume), SimConfig()))
        state = result.state
    found = _orders.counts(SimResult(state, (1, 2, 3), tuple(steps), ("X",)))
    assert (found["psi_bound_fills"], found["fills"]) == (1, 3)
    assert "ψ-bound fills 1/3 ·" in _orders.line(found, "KRW")
