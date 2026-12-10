"""Appendix C as text, and what `nx.describe(nx.execution)` prints (spec 5.6.2, appendix C)."""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Sequence
from typing import TYPE_CHECKING

from nexusbt.contracts import CapabilityError, CostProfilePolicy
from nexusbt.execution._orders import TRANSITIONS

if TYPE_CHECKING:
    from nexusbt.execution import SimConfig

#: The `SimConfig` fields the session loop reads; every other one it runs at its default.
APPLIED = frozenset({
    "order_type", "at", "information_lag_sessions", "tif", "max_age_sessions",
    "cost_reserve_bps", "withholding", "bonus_shares_tradable", "decimal_ratio",
    "delisting_policy", "unknown_inclusion", "slippage_bps", "sizing_rounding",
    "cash_negative_allowed", "tradability_rules", "rights", "unsupported", "kr_limit_tolerance",
    "bps", "statutory", "max_participation", "max_bar_participation", "adv_window",
    "adv_min_obs", "min_trade_value", "min_trade_weight", "rebalance_band", "band_mode",
    "capacity_basis", "volume_cap", "max_open_auction_participation",
})  # fmt: skip
#: The `zipline` preset's knobs that no `nexusbt.toml` key gives (5.6.15, appendix C); its
#: keys' values are `config`'s (`_presets.ZIPLINE`). `cash_allocation`: no cash constraint.
#: `tif`, `exits` and `scenarios` have an argument, not a key (#923 Decision 8 and its note).
ZIPLINE_ONLY = {
    "fill_model": "zipline-close-v1", "information_lag_sessions": 1,
    "capacity_basis": "same_bar_volume", "tradability_rules": "zero_volume_only",
    "cash_negative_allowed": True, "cash_allocation": "none",
    "sizing_rounding": "trunc_toward_zero", "slippage_bps": 5.0, "price_grid": "off",
    "scenarios": "off", "short_bans": "off", "tif": "gtc", "exits": "none",
}  # fmt: skip
#: The loop charges the `bps` profile's cost, the verified statutory rows (5.6.8) and the
#: preset's `PER_SHARE` commission (5.6.15): `none`,
#: the default, and `bps` ask for what runs (#918 Decisions, 3; #1085 Decisions, 5). 5.6.8
#: reads these knobs only under `realistic`, or under `bps`; the loop reads `bps`, not
#: `bps_table`.
_REALISTIC_ONLY = frozenset({"impact_y", "impact_a2", "impact_a3", "spread_estimator",
                             "min_half_spread_bps", "max_half_spread_bps"})  # fmt: skip
_BPS_ONLY = frozenset({"bps", "bps_table"})
#: The preset's commission, 5.6.15's `PerShare(0.001, min 0)` with no currency distinction:
#: per share and at least, in the market's currency; the loop books it at each fill of a
#: preset run (#1085 Decision 15). L2-a sets it to 0 in its test code alone (#924 Decision 1).
PER_SHARE = {"per": 0.001, "minimum": 0.0}
#: The preset's `cost_profile`, the setting's own spelling.
PRESET_COSTS = "per_share(0.001)"
#: The preset's values of knobs that ask for it as a whole: its commission is booked, and the
#: rest switch off or name what does not run. Its same-bar volume cap (`capacity_basis`) is
#: read by the loop (5.6.15, #1171), at `max_participation` of the bar's volume.
_PARITY_LATER = {
    "fill_model": ZIPLINE_ONLY["fill_model"], "max_participation": 0.10,
    "cash_allocation": "none",
    "cost_profile": PRESET_COSTS, "cost_sensitivity": (), "scenarios": "off",
    "exits": "none", "price_grid": "off", "money_rounding_rules": "half_up", "shorting": True,
    "max_gross": "none", "max_net": "none", "collateral_ratio": "none", "short_bans": "off",
}  # fmt: skip


def _runs_as_set(name: str, config: SimConfig) -> bool:
    """A knob away from its default that asks for what the loop does: a cost knob of a
    profile the run does not use (5.6.8), or the profile `bps` itself. Or a value of
    `_PARITY_LATER` in a run that has all of them, the preset's own knobs and the close
    fill."""
    preset = ZIPLINE_ONLY | _PARITY_LATER | {"at": "close"}
    if name in _PARITY_LATER and all(getattr(config, k) == v for k, v in preset.items()):
        return True
    profile = config.cost_profile
    if name in _REALISTIC_ONLY:  # `realistic` itself stops
        return profile != CostProfilePolicy.REALISTIC
    if name in _BPS_ONLY:  # `bps_table` too, under `bps`
        return profile != CostProfilePolicy.BPS
    return name == "cost_profile" and profile == CostProfilePolicy.BPS


DASH, MINUS = chr(0x2013), chr(0x2212)  # the appendix's "no such knob" cell, and its minus sign
HEADER = ("Knob", "Default (realistic)", "zipline preset", "Config key / argument", "Section")
#: Appendix C's rows, in its order and its words (without the markup).
# fmt: off
KNOBS: tuple[tuple[str, str, str, str, str], ...] = (
    ("fill_model", "daily-ohlc-adverse-v1", "zipline-close-v1", "preset", "5.6.4, 5.6.15"),
    ("order_type", "market", "market", "[execution] order, nx.execution.*", "3.7"),
    ("at", "open", "close", "[execution] at", "3.7"),
    ("information_lag_sessions", "0", "1", "(preset only)", "5.6.15"),
    ("limit_offset_bps", "0.0", DASH, "[execution] limit_offset_bps", "3.7"),
    ("limit_fill", "through", "(checked against the close)", "[execution] limit_fill", "5.6.4"),
    ("tif (rebalancing)", "gtc", "gtc", "nx.execution.market(tif=)", "3.7"),
    ("max_age_sessions (rebalancing)", "20", "infinite (NeverCancel)",
     "[execution] max_order_age_sessions", "5.6.2"),
    ("exit_max_age_sessions", "None (no expiry, fixed)", DASH, "(fixed)", "5.6.2a"),
    ("trigger_persistence", "persistent (fixed)", "(zipline fixed-version rule, T3.15b)",
     "(fixed)", "5.6.2"),
    ("max_participation", "0.05", "0.10", "[execution] max_participation", "5.6.6"),
    ("capacity_basis", "lagged_adv", "same_bar_volume", "(preset only)", "5.6.6"),
    ("adv_window, adv_min_obs", "20, 10", DASH, "[execution] adv_window, adv_min_obs", "5.6.6"),
    ("tradability_rules", "on", "zero_volume_only", "(preset only)", "5.6.5"),
    ("kr_limit_tolerance", "0.005", DASH, "[execution] kr_limit_tolerance", "5.6.5"),
    ("unknown_tradability", "assume_tradable", "assume_tradable",
     "[execution] unknown_tradability", "5.6.5"),
    ("cash_negative_allowed", "false (order fills; mandatory obligations may go negative)",
     "true", "(preset only)", "5.6.7"),
    ("sizing_rounding", "floor_lot",
     f"trunc_toward_zero (the order, target {MINUS} holding; within 0.0001 of an integer, that "
     "integer; signed values too; decision 2026-12-05, #924)", "(preset only)", "5.6.7, 5.6.15"),
    ("cash_allocation", "proportional_actual_cost_then_fill_ratio_desc", "(no cash constraint)",
     "(fixed)", "5.6.7"),
    ("cost_reserve_bps", "0", "0", "[execution] cost_reserve_bps", "5.6.7"),
    ("intraday_proceeds", "next_phase", DASH, "[execution] intraday_proceeds (fixed)", "5.6.3"),
    ("money_rounding", "integer minor units per entry, half-up", "same", "(fixed)",
     "5.6.1, 5.6.8"),
    ("settlement", "immediate", "immediate", "[settlement] model (reserved)", "5.6.7"),
    ("cost_profile", "none", "per_share(0.001)", "[costs] profile", "5.6.8"),
    ("bps", "none (the user's value per market)", DASH, "[costs.bps]", "5.6.8"),
    ("statutory", "true", "false", "[costs] statutory", "5.6.8, 5.6.15"),
    ("slippage_bps (on price)", "0", "5 (FixedBasisPoints)", "(preset only)", "5.6.15"),
    ("impact_y, impact_a2, impact_a3", "0.5, 0.5, 1.0", DASH, "[costs]", "5.6.8"),
    ("spread_estimator", "abdi_ranaldo", DASH, "(fixed)", "5.6.8"),
    ("min_half_spread_bps, max_half_spread_bps", "{KR 5, US 1}, 200", DASH, "[costs]", "5.6.8"),
    ("cost_sensitivity", "[0, 1, 2]", "off", "[costs] sensitivity", "5.7"),
    ("withholding", "{KR 0, US 0}", "0", "[dividends] withholding", "5.6.11"),
    ("taxes", 'profile = "none", currency = the base currency, pay = "report", pay_month = 5,'
     " no groups", DASH, "[taxes], [taxes.groups.<name>]", "5.6.11a"),
    ("rights", "lapse", "lapse", "[corporate_actions] rights", "5.6.12"),
    ("unsupported", "fail", "fail", "[corporate_actions] unsupported", "5.6.12"),
    ("bonus_shares_tradable", "at_pay_date", "at_ex",
     "[corporate_actions] bonus_shares_tradable", "5.6.10"),
    ("decimal_ratio", "exclude_instrument", DASH, "[corporate_actions] decimal_ratio",
     "5.6.1, 5.6.10"),
    ("delisting_policy", "observed_then_policy", "last_price", "[delisting] policy", "5.6.13"),
    ("unknown_inclusion", "conservative", DASH, "[delisting] unknown_inclusion", "5.6.13"),
    ("scenarios", "gross (= cost0x, once), cost2x, delist_lo, delist_hi; ca_exit_lo (ca_exit_hi"
     " = the base run) when the run has a ca_unverified_exit [#150]", "off",
     "backtest(scenarios=)", "3.8"),
    ("market_rules", "a pack version per market (KR@1, US@1) or untested", "same",
     "[markets] allow_untested", "4.7"),
    ("exits", "none", "none", "Strategy(exits=)", "3.7"),
    ("fill_resolution", "1d", "1d", "(set by the data)", "5.6.4"),
    ("max_bar_participation", "0.10", "(the same-bar 10% stands in)",
     "[execution] max_bar_participation", "5.6.6"),
    ("volume_cap", "session", "(the same-bar 10% stands in)", "[execution] volume_cap",
     "5.6.6"),
    ("max_open_auction_participation", "0.10", "(the same-bar 10% stands in)",
     "[execution] max_open_auction_participation", "5.6.6"),
    ("price_grid", "on (instrument → market_rules → pack → minimum unit; comparison ="
     " base_unit integers)", "off", "(pack and data)", "5.6.4a"),
    ("money_rounding_rules", "pack [rounding] (KR: commissions, taxes and withholding down,"
     " the rest half_up; US half_up)", "half_up", "[rounding.<MARKET>]", "5.6.1"),
    ("min_trade_value, min_trade_weight, rebalance_band, band_mode", "0, 0, none, edge", "off",
     "[execution]", "5.6.7"),
    ("tiebreak", "hash (fixed salt, independent of date)", "id", "[portfolio] tiebreak", "3.7"),
    ("band_entries, on_missing", "skip, drop", DASH, "[portfolio], top(on_missing=)", "5.5.3"),
    ("bps_table", "none", DASH, "[costs] bps_table", "5.6.8 [V31-27]"),
    ("shorting", "enabled = false", "negative holdings allowed", "[shorting] enabled", "5.6"),
    ("max_gross, max_net", f"1.0, [{MINUS}1, 1] (closed interval ∋ 0)", "none", "[shorting]",
     "5.5.2"),
    ("exposure_stage", "called only when enabled = true", DASH, "[shorting] enabled", "5.5.2"),
    ("borrow_bps, collateral_ratio, short_rebate_bps, day_count",
     "0, 0.5, 0, KR 365 / US 360 (pack)", "0, none, 0, " + DASH,
     "[shorting], pack [shorting] day_count", "5.6.3, 5.6.7"),
    ("cash_rate_bps", "0", "0", "[account] cash_rate_bps", "5.6.3"),
    ("account_type", "cash", DASH, "[account] type", "5.6.7a"),
    ("initial_margin, maintenance_margin", "pack seed (US 0.50, 0.25, unverified; no KR seed)",
     DASH, "[account] initial_margin, maintenance_margin", "5.6.7a"),
    ("debit_rate_bps", "0", DASH, "[account] debit_rate_bps", "5.6.3, 5.6.7a"),
    ("ruin_policy", "stop_new_orders (fixed: new orders stop, obligations as negative cash, no"
     " forced liquidation)", DASH, "(fixed)", "5.6.7"),
    ("short_bans", "pack [shorting] ban_table", "off", "(pack)", "5.6.5"),
)
# fmt: on


def _grid(rows: Sequence[tuple[str, ...]]) -> str:
    """Rows as a text table under their first row, each column as wide as its longest cell."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = [" | ".join(map(str.ljust, row, widths)).rstrip() for row in rows]
    return "\n".join([lines[0], "-+-".join("-" * w for w in widths), *lines[1:]])


def _shown(value: object) -> str:
    """A knob's value as the config writes it: an enum by its value."""
    return repr(value.value if isinstance(value, enum.Enum) else value)


#: What the loop reads but only for a market order: a limit order stops its first decision,
#: so a thin backtest names it before the run (`thin`).
_MARKET_ONLY = frozenset({"order_type"})


def refuse_unapplied(
    config: SimConfig, *, thin: bool = False, also: Sequence[tuple[str, str]] = ()
) -> None:
    """E18 before the run where a knob the loop does not read is set away from its default to
    a value that asks for other than what the loop does, naming every such knob at once with
    its value and its default (#918 Decisions, 2 and 3). `thin` is a thin backtest's, which
    names a limit order too, and `also` the other requests it does not
    do, as (name, line): they are in the same E18 (#919 Decision 46)."""
    held = APPLIED - _MARKET_ONLY if thin else APPLIED
    off = [(f.name, getattr(config, f.name), f.default) for f in dataclasses.fields(config)
           if f.name not in held and getattr(config, f.name) != f.default
           and not _runs_as_set(f.name, config)]  # fmt: skip
    if not off and not also:
        return
    lines = [line for _, line in also]
    lines += [f"{name}={_shown(value)} is set but this version does not apply it (default"
              f" {_shown(default)}); set it back to {_shown(default)} or wait for the ticket that"
              " adds it" for name, value, default in off]  # fmt: skip
    names = ", ".join([name for name, _ in also] + [name for name, _, _ in off])
    raise CapabilityError(
        what="\n".join(lines),
        where=("" if also else "SimConfig, ") + f"before the first session: {names}",
        why="the run would go on as if each were at its default, a result the settings did not"
            " ask for",
        fix=("take each request named above out of the strategy and the settings: one market,"
             " no costs= or execution=, each knob at its default" if also
             else "set each knob named above back to its default"),
        more="spec appendix C and 6.6 E18",
        layer=f"config — {'' if also else 'SimConfig '}{names}",
    )  # fmt: skip


def table() -> str:
    """`nx.describe(nx.execution)` (T3.4): the order statuses with the statuses each may go to
    (5.6.2), then every `SimConfig` knob in appendix C's order."""
    moves = [("Status", "Allowed transitions")]
    for was, to in TRANSITIONS.items():
        moves.append((was.name, ", ".join(s.name for s in sorted(to)) or "(end)"))
    return f"{_grid(moves)}\n\n{_grid([HEADER, *KNOBS])}"
