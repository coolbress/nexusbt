"""The execution cases against the engine (spec 8.2, 5.6.3): the session loop."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import yaml

from nexusbt.accounting import AccountState
from nexusbt.contracts import ExecutionAtPolicy, OrderTypePolicy, Phase, SessionInputs
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution._orders import Status

pytestmark = pytest.mark.golden

CASES = Path(__file__).parent / "cases"


def test_G15() -> None:  # noqa: N802 - plan T3.4's name
    """G-15: a buy of 500 that a halt carries over is `CANCELLED(replaced)` by the next
    decision, and only that decision's order of 300 fills. Every row of the case is read from
    the loop's states and events; the stale valuation price of the halted session is the last
    close before it (no event took effect), as 5.6.3 (6) gives it."""
    case = yaml.safe_load((CASES / "G-15.yaml").read_text(encoding="utf-8"))
    settings, placed = case["settings"], case["settings"]["execution"]
    assert (placed, settings["costs"], settings["cost_reserve_bps"]) == (
        {"at": "open", "order": "market", "tif": "gtc"}, {"profile": "none"}, 0)  # fmt: skip
    config = SimConfig(at=ExecutionAtPolicy(placed["at"]), tif=placed["tif"],
                       order_type=OrderTypePolicy(placed["order"]))  # fmt: skip
    weights = {t["decision"]: t["weight"] for t in case["input"]["targets"]}
    state, last_close = AccountState.start(1, settings["capital_minor"]), math.nan
    seen: dict[tuple[str, str], tuple[AccountState, AccountState, dict[int, str | None], int]] = {}
    why: list[tuple[str, str, int, str, str | None]] = []
    for n, bar in enumerate(case["bars"]["bars_1d"], start=1):
        day = bar["session_date"]
        price = {k: np.array([math.nan if bar[k] is None else bar[k]]) for k in ("open", "close")}
        last_close = last_close if bar["close"] is None else bar["close"]
        target = np.array([weights[day]]) if day in weights else None
        inputs = SessionInputs(n, price["open"], price["close"], np.array([last_close]),
                               np.array([settings["lot_size"]]), 0, target)  # fmt: skip
        result = step_session(state, None, inputs, config)
        states, v = result.after, result.value_minor
        why += [(day, p.name, e.order_seq, e.kind, e.reason) for p, e in result.events if e.reason]
        for phase in Phase:
            reasons = {e.order_seq: e.reason for p, e in result.events if p is phase}
            before = states[phase - 1] if phase else state
            seen[day, phase.name.lower()] = (before, states[phase], reasons, v)
        state = result.state
    for row in case["expected"]:
        before, after, reasons, value = seen[row["session"], row["phase"]]
        if row["order"] is None:  # the sleeve: its cash, its holding and its value
            assert (after.cash_minor, int(after.qty[0])) == (row["cash_minor"], row["qty"])
            assert row["value_minor"] in (None, value)
            continue
        k = row["order"] - 1
        assert Status(after.order_status[k]).name == row["status"]
        assert reasons.get(k) == row["reason"]
        assert row["order_qty"] in (None, int(after.order_requested_qty[k]))
        filled_before = int(before.order_filled_qty[k]) if k < len(before.order_seq) else 0
        assert row["fill_qty"] in (None, int(after.order_filled_qty[k]) - filled_before)
    assert len(case["expected"]) == 9
    # The case's note: the one reason-carrying event of the run is the decision's `replaced`.
    assert why == [("2020-01-03", "DECISION", 0, "CANCELLED", "replaced")]
    # The quantities the case leaves null: the replaced order keeps nothing remaining, and the
    # one that filled has nothing left (#911 Decisions; requested / filled / cancelled /
    # remaining).
    found = [[int(getattr(state, f"order_{k}_qty")[row]) for k in
              ("requested", "filled", "cancelled", "remaining")] for row in range(2)]  # fmt: skip
    assert found == [[500, 0, 500, 0], [300, 300, 0, 0]]
    assert state.order_decision_price.tolist() == [10_000.0, 10_000.0]  # the second: stale
    assert (state.cash_minor, state.qty.tolist()) == (7_000_000, [300])
