"""The `zipline` preset's values of `nexusbt.toml` keys (5.6.15, appendix C's zipline column;
T3.15a, #923). The knobs no key gives are `execution`'s (`_knobs.ZIPLINE_ONLY`).

A key here changes what a row of 5.6.15's table fixes, so one given beside the preset is E16,
also with the preset's own value (decision 2026-12-05, #923). Where a row says a thing is
off or there is none, the value is the key's own way of saying so, or the word `none`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

from nexusbt.config._places import Place
from nexusbt.contracts import (
    BandModePolicy,
    BonusSharesTradablePolicy,
    ConfigError,
    DelistingPolicy,
    ExecutionAtPolicy,
    OrderTypePolicy,
    RightsPolicy,
    TiebreakPolicy,
    UnknownTradabilityPolicy,
    UnsupportedPolicy,
)

#: `table.key` → value. `None` is `max_order_age_sessions`' "infinite".
ZIPLINE: Mapping[str, Any] = {
    "execution.order": OrderTypePolicy.MARKET,
    "execution.at": ExecutionAtPolicy.CLOSE,
    # a limit's trigger is judged on the close alone (T3.15b): the default stays
    "execution.limit_fill": None,
    "execution.max_order_age_sessions": None,
    "execution.max_participation": 0.10,
    "execution.max_bar_participation": None,  # "the same-bar 10% stands in": the default stays
    "execution.volume_cap": None,  # the same, and so for the comparison mode (#1154)
    "execution.max_open_auction_participation": None,  # and the opening auction's (#1154)
    "execution.unknown_tradability": UnknownTradabilityPolicy.ASSUME_TRADABLE,
    "execution.cost_reserve_bps": 0.0,
    "execution.min_trade_value": 0,
    "execution.min_trade_weight": 0.0,
    "execution.rebalance_band": None,
    "execution.band_mode": BandModePolicy.EDGE,
    "settlement.model": "immediate",
    "costs.profile": "per_share(0.001)",  # booked at each fill (#1085 Decision 15)
    "costs.statutory": False,  # zipline books no statutory charge (#1085 Decisions, 5)
    "costs.sensitivity": [],
    "delisting.scenarios": False,
    "delisting.policy": DelistingPolicy.LAST_PRICE,  # its own value (#924 Decisions, 2)
    "dividends.withholding": 0.0,
    "corporate_actions.rights": RightsPolicy.LAPSE,
    "corporate_actions.unsupported": UnsupportedPolicy.FAIL,
    "corporate_actions.bonus_shares_tradable": BonusSharesTradablePolicy.AT_EX,
    "portfolio.tiebreak": TiebreakPolicy.ID,
    "shorting.enabled": True,
    "shorting.max_gross": "none",
    "shorting.max_net": "none",
    "shorting.borrow_bps": 0,
    "shorting.collateral_ratio": "none",
    "shorting.short_rebate_bps": 0,
    "account.cash_rate_bps": 0,
    "account.cash_rate": None,  # a dated series would replace the rate of 0
}
#: The keys whose row states its rule in words and gives no value: the default stands, also
#: over a farther place's value.
_KEPT = frozenset({"execution.limit_fill", "execution.max_bar_participation",
                   "execution.volume_cap", "execution.max_open_auction_participation"})  # fmt: skip
#: The keys that are one value per market.
_BY_MARKET = frozenset({
    "dividends.withholding", "shorting.borrow_bps", "shorting.collateral_ratio",
    "shorting.short_rebate_bps",
})  # fmt: skip


def refuse_beside(given: Mapping[str, tuple[Place, Any]]) -> None:
    """E16 for a key of `given`, the run's own height, that the preset fixes (3.11)."""
    found = sorted(k for k in given if k in ZIPLINE or k.startswith("rounding."))
    if not found:
        return
    said = ", ".join(f"{key} ({given[key][0]})" for key in found)
    raise ConfigError(
        what=f"preset='zipline' fixes {said}, given beside it",
        where=f"argument {found[0]}",
        why="changing a value of the comparison preset ends the comparison (3.11, 5.6.15)",
        fix=f"leave {', '.join(found)} out",
        more="spec 3.11 and 5.6.15",
        layer=f"config — argument {found[0]}",
    )


def refuse_scenarios(argument: str) -> NoReturn:
    """E16 for a list of scenario names beside the preset (#923 Decision 8): `argument` is
    `scenarios` of `backtest()` or the command line. True and False ask for no name."""
    raise ConfigError(
        what=f"preset='zipline' runs no scenario, and {argument} names some beside it",
        where=f"argument {argument}",
        why="5.6.15 fixes the comparison preset's cost sensitivity and scenarios off (3.11)",
        fix=f"leave {argument} out",
        more="spec 3.11 and 5.6.15",
        layer=f"config — argument {argument}",
    )


def apply(
    values: dict[str, dict[str, Any]],
    places: dict[str, list[tuple[Place, Any]]],
    markets: tuple[str, ...],
    defaults: Mapping[str, Mapping[str, Any]],
) -> None:
    """The preset's values over what a farther place gave, each at the place `preset`."""
    preset = dict(ZIPLINE) | {f"rounding.{m}": "half_up" for m in markets}
    for key, value in preset.items():
        table, name = key.split(".", 1)
        if key in _KEPT:
            if key not in places:  # nobody gave it: it is the default's
                continue
            value = defaults[table][name]
        own = dict.fromkeys(markets, value) if key in _BY_MARKET else value
        values[table][name] = own
        places.setdefault(key, []).append((Place.PRESET, own))
