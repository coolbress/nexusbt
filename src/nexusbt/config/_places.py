"""The places a setting comes from (3.11), and what a run's manifest records of them (5.9.2;
#919 Decisions, 8 to 15). The manifest may be handed to someone else, so what would show
this machine is masked in it."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from nexusbt.contracts import FOLDER, LOCAL
from nexusbt.contracts._machine import names_this_machine


class Place(StrEnum):
    """3.11's six words. `preset` is `zipline`'s alone: `realistic` chooses no value."""

    CLI = "CLI"
    BACKTEST = "backtest()"
    PRESET = "preset"
    STRATEGY = "strategy"
    FILE = "nexusbt.toml"
    DEFAULT = "default"


#: The keys 3.11 gives a path or a folder to: only their default or empty value is shown.
PATHS = frozenset({
    "data.root", "data.path", "runs.dir", "live.book_dir", "live.orders_dir",
    "costs.table", "costs.provisional_table",
})  # fmt: skip
#: A string with a path's shape, under any other key: a separator, `~` first, a data file's end.
_A_PATH = re.compile(r"[/\\]|^~|\.(csv|parquet)$", re.IGNORECASE)
#: The keys 3.11 takes as one number for every market or as a table by market.
BY_MARKET = frozenset({
    "account.cash_rate_bps", "account.debit_rate_bps", "execution.min_trade_value",
})  # fmt: skip


def same(key: str, one: Any, other: Any, markets: tuple[str, ...], default: Any,
         by_market: bool = False) -> bool:  # fmt: skip
    """Whether two givings of `key` are one value, as validated. A key written as one number
    or as a table by market is compared market by market, a market the table leaves out at
    the key's default (#919 Decisions, 10 and 14). So is `by_market`, a preset's table over
    every market, against the table it replaced, which may name some of them."""
    if by_market:
        default = getattr(default, "value", default)  # "the same in every market"
    if (by_market or key in BY_MARKET) and markets:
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


def _masked(value: Any, names: bool = True) -> Any:
    """`value` with each string of a path's shape masked, in a list or a table too."""
    if isinstance(value, dict):
        return {k: _masked(x, names) for k, x in value.items()}
    if isinstance(value, list):
        return [_masked(x, names) for x in value]
    return LOCAL if isinstance(value, str) and _local(value, names) else value


def _local(text: str, names: bool = True) -> bool:
    """Whether `text` shows this machine: a path's shape, or, with `names`, one of its names
    whatever the shape (#1003 Decisions 2 to 4)."""
    return bool(_A_PATH.search(text)) or (names and names_this_machine(text))


def _names_a_path(value: Any, names: bool = True) -> bool:
    """Whether a name in a table of `value`, a group's or an entry's, has a path's shape."""
    if isinstance(value, dict):
        return any(_local(str(k), names) or _names_a_path(x, names) for k, x in value.items())
    return isinstance(value, list) and any(_names_a_path(x, names) for x in value)


def _shared(key: str, value: Any, place: Place, default: Any) -> Any:
    """`value` of `key` as the manifest writes it (5.9.2; #919 Decisions, 11, 13 and 15):
    nothing that shows this machine's paths, account or folders."""
    if key == "project.name" and place is Place.DEFAULT:
        return FOLDER
    if key in PATHS:
        return _json(value) if value in (default, None, "") else LOCAL
    value = _json(value)
    names = key != "params"  # the parameters keep the names written in them (#1003, 4)
    # a masked name alone could make two entries one: the whole value goes
    return LOCAL if _names_a_path(value, names) else _masked(value, names)


def record(
    values: Mapping[str, Mapping[str, Any]],
    given: Mapping[str, tuple[tuple[Place, Any], ...]],
    defaults: Mapping[str, Mapping[str, Any]],
    markets: tuple[str, ...],
) -> dict[str, Any]:
    """The manifest's `config`, every setting's applied value and its place, and
    `config_overrides`, each value a closer place replaced with a different one, the closest
    first. `given`: per `table.key`, the places that gave it from the farthest, each with its
    value as validated. Values are compared before they are masked."""
    config: dict[str, Any] = {}
    overrides = []
    for table, keys in values.items():
        for name, value in keys.items():
            key = f"{table}.{name}"
            places = given.get(key, ())
            place = places[-1][0] if places else Place.DEFAULT
            default = defaults.get(table, {}).get(name)
            entry = {"value": _shared(key, value, place, default), "place": str(place)}
            config[key] = entry
            tables = place is Place.PRESET and isinstance(value, dict)
            replaced = [
                {"value": _shared(key, was, at, default), "place": str(at)}
                for at, was in reversed(places[:-1])
                if not same(key, was, places[-1][1], markets, default, tables)
            ]
            if replaced:
                overrides.append({"key": key, **entry, "replaced": replaced})
    return {"config": config, "config_overrides": overrides}
