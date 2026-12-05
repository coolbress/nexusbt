"""The session loop's knobs (appendix C) from the resolved settings (3.11), for
`nx.backtest` (T3.13c, #919)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nexusbt.config._places import Place
from nexusbt.contracts import CapabilityError
from nexusbt.execution import SimConfig
from nexusbt.execution._knobs import ZIPLINE_ONLY

if TYPE_CHECKING:
    from nexusbt.config import Config

#: Each `nexusbt.toml` key that is a loop knob, with the `SimConfig` field.
#: Two are not here. `account.cash_rate_bps`: M1b books no interest, and it is the Sharpe's
#: `rf_t` alone (the owner, 2026-11-28). `portfolio.tiebreak`: the targets are built with it
#: (#908), and the loop, which reads it nowhere, would refuse "id".
#: `[rounding.<MARKET>]`, a key per market, is read in `loop_knobs`.
KNOBS = {f"execution.{k}": k for k in (
    "at", "limit_offset_bps", "limit_fill", "max_participation", "max_bar_participation",
    "min_trade_value", "min_trade_weight", "rebalance_band", "band_mode", "adv_window",
    "adv_min_obs", "kr_limit_tolerance", "unknown_tradability", "cost_reserve_bps",
)} | {f"costs.{k}": k for k in (
    "provisional_bps", "provisional_table", "impact_y", "impact_a2", "impact_a3",
    "min_half_spread_bps", "max_half_spread_bps",
)} | {f"corporate_actions.{k}": k for k in (
    "rights", "unsupported", "bonus_shares_tradable", "decimal_ratio",
)} | {f"shorting.{k}": k for k in (
    "max_gross", "max_net", "borrow_bps", "collateral_ratio", "short_rebate_bps",
)} | {f"account.{k}": k for k in ("initial_margin", "maintenance_margin", "debit_rate_bps")} | {
    "execution.order": "order_type", "execution.max_order_age_sessions": "max_age_sessions",
    "costs.profile": "cost_profile", "costs.sensitivity": "cost_sensitivity",
    "dividends.withholding": "withholding", "delisting.policy": "delisting_policy",
    "delisting.unknown_inclusion": "unknown_inclusion",
    "portfolio.band_entries": "band_entries", "shorting.enabled": "shorting",
    "account.type": "account_type", "taxes.profile": "taxes",
}  # fmt: skip


def loop_knobs(config: Config, market: str) -> SimConfig:
    """The knobs a place gave (3.11); one nobody gave keeps `SimConfig`'s default, so the
    loop's E18 for a knob it does not apply (`refuse_unapplied`) names what a person set. A
    table by market gives the run's market its cell. An `[account] cash_rate` series is E18
    (#919 Decisions, 23)."""
    if config.values["account"]["cash_rate"] is not None:
        raise CapabilityError(
            what="[account] cash_rate names a dated series, which this version does not read",
            where="[account] cash_rate", why="this version reads the constant cash_rate_bps only",
            fix="leave [account] cash_rate out and give [account] cash_rate_bps",
            more="spec 5.7 and 6.6 E18", layer="config — [account] cash_rate",
        )  # fmt: skip
    zipline = config.values["defaults"]["preset"] == "zipline"
    found: dict[str, Any] = dict(ZIPLINE_ONLY) if zipline else {}
    if f"rounding.{market}" in config.given:
        found["money_rounding_rules"] = config.values["rounding"][market]
    for key, name in KNOBS.items():
        if key not in config.given:
            continue
        table, written = key.split(".")
        value = config.values[table][written]
        if isinstance(value, dict):  # every knob's table is by market
            if market not in value:
                continue
            value = value[market]
        if name == "taxes" and value == "none":
            continue
        found[name] = tuple(value) if isinstance(value, list) else value
    return SimConfig(**found)


def preset_set(config: Config) -> set[str]:
    """The `SimConfig` fields a preset set: its own, and those of the keys it gave."""
    if config.values["defaults"]["preset"] != "zipline":
        return set()
    keys = {key for key, places in config.given.items() if places[-1][0] is Place.PRESET}
    rounding = {"money_rounding_rules"} if any(k.startswith("rounding.") for k in keys) else set()
    return set(ZIPLINE_ONLY) | {KNOBS[k] for k in keys if k in KNOBS} | rounding
