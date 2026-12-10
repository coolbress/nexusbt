"""Orders (columnar order table), fill models, costs, sizing, the daily state machine, presets."""

from __future__ import annotations

from dataclasses import dataclass

import nexusbt.contracts as c
from nexusbt.execution._loop import StepResult as StepResult
from nexusbt.execution._loop import step_session as step_session
from nexusbt.execution._simulate import SimResult as SimResult
from nexusbt.execution._simulate import simulate as simulate


@dataclass(frozen=True, slots=True)
class SimConfig:
    """Every knob of appendix C, in its order, with the default of its `realistic` column.
    A knob whose default the appendix gives per market, from the pack, or in words is `None`
    here until the ticket that reads it: nothing is resolved in this class."""

    fill_model: str = "daily-ohlc-adverse-v1"
    order_type: c.OrderTypePolicy = c.OrderTypePolicy.MARKET
    at: c.ExecutionAtPolicy = c.ExecutionAtPolicy.OPEN
    information_lag_sessions: int = 0
    limit_offset_bps: float = 0.0
    limit_fill: c.LimitFillPolicy = c.LimitFillPolicy.THROUGH
    tif: str = "gtc"
    max_age_sessions: int | None = 20
    exit_max_age_sessions: None = None
    trigger_persistence: str = "persistent"
    max_participation: float = 0.05
    capacity_basis: str = "lagged_adv"
    adv_window: int = 20
    adv_min_obs: int = 10
    tradability_rules: str = "on"
    kr_limit_tolerance: float = 0.005
    unknown_tradability: c.UnknownTradabilityPolicy = c.UnknownTradabilityPolicy.ASSUME_TRADABLE
    cash_negative_allowed: bool = False
    sizing_rounding: str = "floor_lot"
    cash_allocation: str = "proportional_actual_cost_then_fill_ratio_desc"
    cost_reserve_bps: float = 0.0
    intraday_proceeds: str = "next_phase"
    money_rounding: object = None
    settlement: str = "immediate"
    cost_profile: c.CostProfilePolicy = c.CostProfilePolicy.NONE
    bps: object = None
    statutory: bool = True
    slippage_bps: float = 0.0
    impact_y: float = 0.5
    impact_a2: float = 0.5
    impact_a3: float = 1.0
    spread_estimator: str = "abdi_ranaldo"
    min_half_spread_bps: object = None
    max_half_spread_bps: float = 200.0
    cost_sensitivity: tuple[float, ...] = (0, 1, 2)
    withholding: object = None
    taxes: object = None
    rights: c.RightsPolicy = c.RightsPolicy.LAPSE
    unsupported: c.UnsupportedPolicy = c.UnsupportedPolicy.FAIL
    bonus_shares_tradable: c.BonusSharesTradablePolicy = c.BonusSharesTradablePolicy.AT_PAY_DATE
    decimal_ratio: c.DecimalRatioPolicy = c.DecimalRatioPolicy.EXCLUDE_INSTRUMENT
    delisting_policy: c.DelistingPolicy = c.DelistingPolicy.OBSERVED_THEN_POLICY
    unknown_inclusion: c.UnknownInclusionPolicy = c.UnknownInclusionPolicy.CONSERVATIVE
    scenarios: object = None
    market_rules: object = None
    exits: object = None
    fill_resolution: str = "1d"
    max_bar_participation: float = 0.10
    volume_cap: c.VolumeCapPolicy = c.VolumeCapPolicy.SESSION
    max_open_auction_participation: float = 0.10
    price_grid: str = "on"
    money_rounding_rules: object = None
    min_trade_value: float = 0.0
    min_trade_weight: float = 0.0
    rebalance_band: float | None = None
    band_mode: c.BandModePolicy = c.BandModePolicy.EDGE
    tiebreak: c.TiebreakPolicy = c.TiebreakPolicy.HASH
    band_entries: c.BandEntriesPolicy = c.BandEntriesPolicy.SKIP
    on_missing: str = "drop"
    bps_table: str | None = None
    shorting: bool = False
    max_gross: float = 1.0
    max_net: tuple[float, float] = (-1.0, 1.0)
    exposure_stage: object = None
    borrow_bps: float = 0.0
    collateral_ratio: float = 0.5
    short_rebate_bps: float = 0.0
    day_count: object = None
    cash_rate_bps: float = 0.0
    account_type: c.AccountTypePolicy = c.AccountTypePolicy.CASH
    initial_margin: object = None
    maintenance_margin: object = None
    debit_rate_bps: float = 0.0
    ruin_policy: str = "stop_new_orders"
    short_bans: object = None

    def __post_init__(self) -> None:
        if not 0 <= self.cost_reserve_bps <= 500:  # 3.11's range of the key
            raise ValueError(f"cost_reserve_bps is {self.cost_reserve_bps}: use 0 to 500")
        # 5.6.15's one value beside the default. It moves the row the signal is read at, which
        # the targets' builder applies: `step_session` is given targets already made.
        if self.information_lag_sessions not in (0, 1):
            raise ValueError(f"information_lag_sessions is {self.information_lag_sessions}:"
                             " use 0 or 1")  # fmt: skip
        if self.sizing_rounding not in ("floor_lot", "trunc_toward_zero"):  # appendix C's two
            raise ValueError(f"sizing_rounding is {self.sizing_rounding!r}: use 'floor_lot' or"
                             " 'trunc_toward_zero'")  # fmt: skip
        if self.capacity_basis not in ("lagged_adv", "same_bar_volume"):  # appendix C's two
            raise ValueError(f"capacity_basis is {self.capacity_basis!r}: use 'lagged_adv' or"
                             " 'same_bar_volume'")  # fmt: skip
        if self.tradability_rules not in ("on", "zero_volume_only"):
            raise ValueError(f"tradability_rules is {self.tradability_rules!r}: use 'on' or"
                             " 'zero_volume_only'")  # fmt: skip
