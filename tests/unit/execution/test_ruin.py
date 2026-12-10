"""The long-only ruin check in the session loop (5.6.7; T3.13c, #919). The decisions named are
#919's. The short side's ruin is T4.15a's."""

from __future__ import annotations

import dataclasses
import datetime as dt

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import add_row
from nexusbt.contracts import Phase, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._loop import Partial, run_phases
from nexusbt.execution._orders import NO_ORDER, Side, Status
from nexusbt.execution._resume import cut, restore

pytestmark = pytest.mark.unit


def session(t: int, weight: list[float] | None = None,
            prices: tuple[float, float] = (100.0, 100.0)) -> SessionInputs:  # fmt: skip
    """A and B at `prices` in won; B's open is missing, so an order for B waits."""
    mark = np.array(prices)
    opens = np.array([prices[0], np.nan])
    target = None if weight is None else np.array(weight)
    return SessionInputs(t, opens, mark, mark, np.ones(2, np.int64), 0, target)


def waiting_buy(cash: int) -> AccountState:
    """`cash` and a market order to buy 10 B, due at session 1."""
    return o.add(AccountState.start(2, cash), instrument_idx=1, side=Side.BUY, requested_qty=10,
                 decision_price=100.0, eligible_from_session=1)  # fmt: skip


def told(result: StepResult) -> list[tuple[str, int, str, str | None]]:
    return [(p.name, e.order_seq, e.kind, e.reason) for p, e in result.events]


def owed(state: AccountState, amount: int, pay_session: int) -> AccountState:
    return add_row(state, "receivable", kind=0, instrument_idx=0, amount_minor=amount,
                   pay_session=pay_session, estimated=False, ts_known=0)  # fmt: skip


def test_ruin_at_close_cancels_the_orders_and_skips_every_decision_after_it() -> None:
    first = step_session(waiting_buy(0), session(1, weight=[1.0, 0.0]), SimConfig())
    assert (first.state.ruined, first.state.ruined_session) == (True, 1)
    assert ("CLOSE_MARK", 0, "CANCELLED", "ruined") in told(first)
    # the same session's decision makes no order: one event of the decision, of no order
    assert told(first)[-1] == ("DECISION", NO_ORDER, "order_suppressed", "ruined")
    # `new_listing`: false on the order's event, none on the decision's (#1087 Decisions, 4, 5)
    assert [e.new_listing for _, e in first.events][-2:] == [False, None]
    assert first.state.order_status.tolist() == [Status.CANCELLED]
    # not undone, whatever comes in later
    richer = dataclasses.replace(first.state, cash_minor=5_000)
    later = step_session(richer, session(2, weight=[1.0, 0.0]), SimConfig())
    assert (later.state.ruined, later.state.ruined_session) == (True, 1)
    assert told(later) == [("DECISION", NO_ORDER, "order_suppressed", "ruined")]
    assert later.state.order_status.tolist() == [Status.CANCELLED]


def test_a_checkpoint_keeps_the_ruin_and_the_skipped_decision() -> None:
    inputs = session(1, weight=[1.0, 0.0])
    through = run_phases(Partial(waiting_buy(0)), inputs, SimConfig(), Phase.DECISION)
    back = restore(*cut(through, dt.date(2024, 1, 3), ["s"]))
    assert (back.state.ruined, back.state.ruined_session) == (True, 1)
    assert [(p, e.order_seq, e.kind, e.reason) for p, e in back.events] == [
        (p, e.order_seq, e.kind, e.reason) for p, e in through.events
    ]


def test_a_receivable_of_zero_keeps_a_sleeve_from_ruin_until_it_is_paid() -> None:
    # Decision 26: holdings and cash at 0, a dividend receivable of 0 paid at session 3
    state = owed(AccountState.start(2, 0), 0, 3)
    for t in (1, 2):
        result = step_session(state, session(t), SimConfig())
        state = result.state
        assert state.ruined is False
    paid = step_session(state, session(3), SimConfig())
    assert (paid.state.ruined, paid.state.ruined_session) == (True, 3)


def test_a_payable_is_not_owed_to_the_sleeve() -> None:
    # -100 to pay and nothing else: 5.6.7, an obligation can take the sleeve below 0
    result = step_session(owed(AccountState.start(2, 0), -100, 9), session(1), SimConfig())
    assert (result.value_minor, result.state.ruined) == (-100, True)


@pytest.mark.parametrize("paying", [1_000, 1_500], ids=["V is 0", "V below 0"])
def test_a_value_of_zero_or_less_that_is_not_ruin_targets_nothing(paying: int) -> None:
    """Decision 24: 10 A worth 1,000, a payable as large or larger, and an amount still
    unknown: the next decision picks B at 100%; nothing is bought, A is sold, and the
    waiting order is replaced."""
    shares = np.array([10, 0])
    state = dataclasses.replace(waiting_buy(0), qty=shares, sellable_qty=shares)
    state = add_row(owed(state, -paying, 9), "entitlement", instrument_idx=0, qty=10,
                    ts_terms_expected=-1, amount_minor=0)  # fmt: skip
    result = step_session(state, session(1, weight=[0.0, 1.0]), SimConfig())
    after = result.state
    assert after.ruined is False
    assert result.value_minor == 1_000 - paying
    assert ("DECISION", 0, "CANCELLED", "replaced") in told(result)
    new = after.order_status == Status.NEW
    assert (after.order_side[new].tolist(), after.order_instrument_idx[new].tolist()) == (
        [Side.SELL], [0])  # fmt: skip
    assert after.order_requested_qty[new].tolist() == [10]
