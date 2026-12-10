"""Appendix C [SC-11]: `SimConfig`'s fields and `nx.describe(nx.execution)` (T3.4, #911). The
rows are read from the spec's own table; the expected defaults are written by hand from it."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import numpy as np
import pytest

import nexusbt as nx
import nexusbt.execution
from nexusbt.accounting import AccountState
from nexusbt.contracts import CapabilityError, CostProfilePolicy, SessionInputs
from nexusbt.execution import SimConfig, _knobs, step_session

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
    "intraday_proceeds": "next_phase", "settlement": "immediate", "cost_profile": "none",
    "bps": None, "statutory": True, "slippage_bps": 0, "impact_y": 0.5, "impact_a2": 0.5,
    "impact_a3": 1.0,
    "spread_estimator": "abdi_ranaldo", "max_half_spread_bps": 200,
    "cost_sensitivity": (0, 1, 2), "rights": "lapse", "unsupported": "fail",
    "bonus_shares_tradable": "at_pay_date", "decimal_ratio": "exclude_instrument",
    "delisting_policy": "observed_then_policy", "unknown_inclusion": "conservative",
    "exits": None, "fill_resolution": "1d", "max_bar_participation": 0.10,
    "volume_cap": "session", "price_grid": "on",
    "max_open_auction_participation": 0.10,
    "min_trade_value": 0, "min_trade_weight": 0, "rebalance_band": None, "band_mode": "edge",
    "tiebreak": "hash", "band_entries": "skip", "on_missing": "drop", "bps_table": None,
    "shorting": False, "max_gross": 1.0, "max_net": (-1, 1), "borrow_bps": 0,
    "collateral_ratio": 0.5, "short_rebate_bps": 0, "cash_rate_bps": 0, "account_type": "cash",
    "debit_rate_bps": 0, "ruin_policy": "stop_new_orders",
}  # fmt: skip
#: Given per market, from the pack, or in words: `None` until the ticket that reads each.
UNRESOLVED = {
    "money_rounding", "min_half_spread_bps", "withholding", "taxes",
    "scenarios", "market_rules", "money_rounding_rules", "exposure_stage", "day_count",
    "initial_margin", "maintenance_margin", "short_bans",
}  # fmt: skip


def test_knobs_match_appendix_C() -> None:  # noqa: N802 - plan T3.4's name
    appendix = SPEC.split("## Appendix C. `SimConfig` knob table [SC-11]")[1].split("\n## ")[0]
    rows = [tuple(cell.strip().replace("`", "").replace("**", "") for cell in line[1:-1].split("|"))
            for line in appendix.splitlines() if line.startswith("| ")]  # fmt: skip
    assert rows[0] == _knobs.HEADER
    assert tuple(rows[1:]) == _knobs.KNOBS  # every row, in the appendix's order and words
    assert len(_knobs.KNOBS) == 62
    # One field per knob, in that order; a row may name several, some with a note in brackets.
    names = [re.sub(r" \(.*\)", "", name) for row in _knobs.KNOBS for name in row[0].split(", ")]
    assert [f.name for f in dataclasses.fields(SimConfig)] == names
    assert len(names) == 75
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


def test_unapplied_knob_stops_before_the_run() -> None:
    # #918 Decisions, 2: a knob the loop does not read yet, set away from its default, is E18
    # at the first session, before any phase, with every such knob named at once.
    one = SessionInputs(0, np.array([100.0]), np.array([100.0]), np.array([100.0]),
                        np.ones(1, np.int64), 0, np.array([1.0]))  # fmt: skip
    start = AccountState.start(1, 1_000_000)
    realistic = CostProfilePolicy.REALISTIC
    knobs = SimConfig(limit_offset_bps=10.0, max_gross=2.0, cost_profile=realistic)
    with pytest.raises(CapabilityError) as stopped:
        step_session(start, one, knobs)
    assert str(stopped.value).splitlines() == [
        "CapabilityError [E18]",
        "  layer  config — SimConfig limit_offset_bps, cost_profile, max_gross",
        "  what   limit_offset_bps=10.0 is set but this version does not apply it (default"
        " 0.0); set it back to 0.0 or wait for the ticket that adds it",
        "         cost_profile='realistic' is set but this version does not apply it (default"
        " 'none'); set it back to 'none' or wait for the ticket that adds it",
        "         max_gross=2.0 is set but this version does not apply it (default 1.0); set"
        " it back to 1.0 or wait for the ticket that adds it",
        "  where  SimConfig, before the first session: limit_offset_bps, cost_profile,"
        " max_gross",
        "  why    the run would go on as if each were at its default, a result the settings did"
        " not ask for",
        "  fix    set each knob named above back to its default",
        "  more   spec appendix C and 6.6 E18",
    ]  # fmt: skip
    # Each of the notes' knobs alone; a knob the loop reads, set away from its default, runs.
    alone = {"shorting": SimConfig(shorting=True),
             "max_gross": SimConfig(max_gross=2.0),
             "price_grid": SimConfig(price_grid="off")}  # fmt: skip
    for name, config in alone.items():
        with pytest.raises(CapabilityError, match=f"layer  config — SimConfig {name}\n"):
            step_session(start, one, config)
    read = SimConfig(tif="day", max_age_sessions=5, cost_reserve_bps=10, max_participation=0.1,
                     max_bar_participation=0.2, adv_window=30, adv_min_obs=5,
                     capacity_basis="same_bar_volume")  # fmt: skip
    assert step_session(start, one, read).state.order_requested_qty.tolist() == [9_990]
    # #918 Decisions, 3: the default `none` runs, and so does a cost knob of a profile not in
    # use (5.6.8), and `statutory` off: no shipped statutory row is verified (#1085 Decisions,
    # 5; ADR 0057). `bps` runs, with the user's value; `realistic` stops with its knobs, and
    # `bps_table`, which the loop does not read, stops too.
    bps, charged = {"buy": 5.0, "sell": 25.0}, CostProfilePolicy.BPS
    for runs in (SimConfig(impact_y=0.3, max_half_spread_bps=50.0),
                 SimConfig(bps=bps, bps_table="t"), SimConfig(statutory=False),
                 SimConfig(cost_profile=charged, bps=bps)):  # fmt: skip
        assert step_session(start, one, runs).state.order_requested_qty.tolist() == [10_000]
    for name, stops in (("bps_table", SimConfig(cost_profile=charged, bps=bps, bps_table="t")),
                        ("cost_profile, impact_y", SimConfig(cost_profile=realistic,
                                                             impact_y=0.3))):  # fmt: skip
        with pytest.raises(CapabilityError, match=f"layer  config — SimConfig {name}\n"):
            step_session(start, one, stops)
    assert _knobs.APPLIED.issubset(f.name for f in dataclasses.fields(SimConfig))
