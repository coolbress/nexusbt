"""Appendix C [SC-11]: `SimConfig`'s fields and `nx.describe(nx.execution)` (T3.4, #911). The
rows are read from the spec's own table; the expected defaults are written by hand from it."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

import nexusbt as nx
import nexusbt.execution
from nexusbt.execution import SimConfig, _knobs

pytestmark = pytest.mark.unit
SPEC = (Path(__file__).parents[3] / "docs/spec/engine-spec-v3.4.md").read_text(encoding="utf-8")
#: The `realistic` column, knob by knob, for the knobs whose cell is one value.
DEFAULTS = {
    "fill_model": "daily-ohlc-adverse-v1", "order_type": "market", "at": "open",
    "information_lag_sessions": 0, "limit_offset_bps": 0.0, "limit_fill": "through",
    "tif": "gtc", "max_age_sessions": 20, "exit_max_age_sessions": None,
    "trigger_persistence": "persistent", "max_participation": 0.05,
    "capacity_basis": "lagged_adv", "adv_window": 20, "adv_min_obs": 10,
    "tradability_rules": "on", "kr_limit_tolerance": 0.005,
    "unknown_tradability": "assume_tradable", "cash_negative_allowed": False,
    "sizing_rounding": "floor_lot",
    "cash_allocation": "proportional_actual_cost_then_fill_ratio_desc", "cost_reserve_bps": 0,
    "intraday_proceeds": "next_phase", "settlement": "immediate", "cost_profile": "provisional",
    "slippage_bps": 0, "impact_y": 0.5, "impact_a2": 0.5, "impact_a3": 1.0,
    "spread_estimator": "abdi_ranaldo", "max_half_spread_bps": 200,
    "cost_sensitivity": (0, 1, 2), "rights": "lapse", "unsupported": "fail",
    "bonus_shares_tradable": "at_pay_date", "decimal_ratio": "exclude_instrument",
    "delisting_policy": "observed_then_policy", "unknown_inclusion": "conservative",
    "exits": None, "fill_resolution": "1d", "max_bar_participation": 0.10, "price_grid": "on",
    "min_trade_value": 0, "min_trade_weight": 0, "rebalance_band": None, "band_mode": "edge",
    "tiebreak": "hash", "band_entries": "skip", "on_missing": "drop", "provisional_table": None,
    "shorting": False, "max_gross": 1.0, "max_net": (-1, 1), "borrow_bps": 0,
    "collateral_ratio": 0.5, "short_rebate_bps": 0, "cash_rate_bps": 0, "account_type": "cash",
    "debit_rate_bps": 0, "ruin_policy": "stop_new_orders",
}  # fmt: skip
#: Given per market, from the pack, or in words: `None` until the ticket that reads each.
UNRESOLVED = {
    "money_rounding", "provisional_bps", "min_half_spread_bps", "withholding", "taxes",
    "scenarios", "market_rules", "money_rounding_rules", "exposure_stage", "day_count",
    "initial_margin", "maintenance_margin", "short_bans",
}  # fmt: skip


def test_knobs_match_appendix_C() -> None:  # noqa: N802 - plan T3.4's name
    appendix = SPEC.split("## Appendix C. `SimConfig` knob table [SC-11]")[1].split("\n## ")[0]
    rows = [tuple(cell.strip().replace("`", "").replace("**", "") for cell in line[1:-1].split("|"))
            for line in appendix.splitlines() if line.startswith("| ")]  # fmt: skip
    assert rows[0] == _knobs.HEADER
    assert tuple(rows[1:]) == _knobs.KNOBS  # every row, in the appendix's order and words
    assert len(_knobs.KNOBS) == 59
    # One field per knob, in that order; a row may name several, some with a note in brackets.
    names = [re.sub(r" \(.*\)", "", name) for row in _knobs.KNOBS for name in row[0].split(", ")]
    assert [f.name for f in dataclasses.fields(SimConfig)] == names
    assert len(names) == 72
    config = SimConfig()
    assert {n: getattr(config, n) for n in DEFAULTS} == DEFAULTS
    assert {n for n in names if n not in DEFAULTS} == UNRESOLVED
    assert all(getattr(config, n) is None for n in UNRESOLVED)
    for bps in (-1, 501, 20_000):  # 3.11: [0, 500]; 10,000 or more would turn a buy into a short
        with pytest.raises(ValueError, match=f"cost_reserve_bps is {bps}: use 0 to 500"):
            SimConfig(cost_reserve_bps=bps)
    assert SimConfig(cost_reserve_bps=500).cost_reserve_bps == 500
    # What `nx.describe(nx.execution)` prints: the transitions of 5.6.2, then the knob table.
    text = str(nx.describe(nexusbt.execution))
    moves, knobs = text.split("\n\n")
    assert moves.splitlines() == [
        "Status           | Allowed transitions",
        "-----------------+--------------------------------------------------------",
        "NEW              | ACCEPTED, CANCELLED, REJECTED",
        "ACCEPTED         | TRIGGERED, PARTIALLY_FILLED, FILLED, CANCELLED, EXPIRED",
        "TRIGGERED        | PARTIALLY_FILLED, FILLED, CANCELLED, EXPIRED",
        "PARTIALLY_FILLED | PARTIALLY_FILLED, FILLED, CANCELLED, EXPIRED",
        "FILLED           | (end)",
        "CANCELLED        | (end)",
        "EXPIRED          | (end)",
        "REJECTED         | (end)",
    ]
    printed = [tuple(cell.strip() for cell in line.split(" | ")) for line in knobs.splitlines()]
    assert [printed[0], *printed[2:]] == [_knobs.HEADER, *_knobs.KNOBS]
    assert knobs.splitlines()[21].startswith("cost_reserve_bps ")
