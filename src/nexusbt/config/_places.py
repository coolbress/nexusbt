"""The places a setting comes from (3.11), and what a run's manifest records of them (5.9.2;
#919 Decisions, 8 to 10, 12 and 14). What would show this machine is not masked here yet:
nothing writes the record to a file."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any


class Place(StrEnum):
    """3.11's words, but for `preset`: `realistic` chooses no value, and `zipline`'s values
    come with its ticket (T3.15a)."""

    CLI = "CLI"
    BACKTEST = "backtest()"
    STRATEGY = "strategy"
    FILE = "nexusbt.toml"
    DEFAULT = "default"


#: The keys 3.11 takes as one number for every market or as a table by market.
BY_MARKET = frozenset({
    "account.cash_rate_bps", "account.debit_rate_bps", "execution.min_trade_value",
})  # fmt: skip


def same(key: str, one: Any, other: Any, markets: tuple[str, ...], default: Any) -> bool:
    """Whether two givings of `key` are one value, as validated. A key written as one number
    or as a table by market is compared market by market, a market the table leaves out at
    the key's default (#919 Decisions, 10 and 14)."""
    if key in BY_MARKET and markets:
        one, other = (
            {m: v.get(m, default) if isinstance(v, dict) else v for m in markets}
            for v in (one, other)
        )
    return bool(one == other)


def plain(value: Any) -> Any:
    """A policy member as its 3.11 string, inside lists and tables too."""
    if isinstance(value, dict):
        return {k: plain(x) for k, x in value.items()}
    if isinstance(value, list):
        return [plain(x) for x in value]
    return str(value) if isinstance(value, StrEnum) else value


def _json(value: Any) -> Any:
    """`value` as JSON holds it. What `plain` leaves that is not one: a default the same in
    every market, read as its number, and the rules pack's default, as "<rules pack>"."""
    value = plain(value)
    if value is None or isinstance(value, dict | list | bool | int | float | str):
        return value
    return getattr(value, "value", repr(value))


def record(
    values: Mapping[str, Mapping[str, Any]],
    given: Mapping[str, tuple[tuple[Place, Any], ...]],
    defaults: Mapping[str, Mapping[str, Any]],
    markets: tuple[str, ...],
) -> dict[str, Any]:
    """The manifest's `config`, every setting's applied value and its place, and
    `config_overrides`, each value a closer place replaced with a different one, the closest
    first. `given`: per `table.key`, the places that gave it from the farthest, each with its
    value as validated."""
    config: dict[str, Any] = {}
    overrides = []
    for table, keys in values.items():
        for name, value in keys.items():
            key = f"{table}.{name}"
            places = given.get(key, ())
            place = places[-1][0] if places else Place.DEFAULT
            default = defaults.get(table, {}).get(name)
            entry = {"value": _json(value), "place": str(place)}
            config[key] = entry
            replaced = [
                {"value": _json(was), "place": str(at)}
                for at, was in reversed(places[:-1])
                if not same(key, was, places[-1][1], markets, default)
            ]
            if replaced:
                overrides.append({"key": key, **entry, "replaced": replaced})
    return {"config": config, "config_overrides": overrides}
