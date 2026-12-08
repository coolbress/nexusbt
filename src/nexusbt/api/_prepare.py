"""What a backtest reads and refuses before its run starts, leaving none recorded (3.8, 3.11,
4.4; T3.13c, #919): settings, market and snapshot, period, decisions, knobs, parameters, and
the manifest's own fields. The decisions named are #919's."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from nexusbt.accounting._state import round_minor
from nexusbt.api import _inputs, _knobs, _pipeline, _record, _rerun
from nexusbt.config import DEFAULTS, Each, _Code, _load_layers, _sleeves, check_bps
from nexusbt.config._places import Place, plain
from nexusbt.config.packs import load_pack
from nexusbt.contracts import CostProfilePolicy, SnapshotError
from nexusbt.data import CapabilityRequest, DataConfig, _snapshot_markets
from nexusbt.data._limits import _resource
from nexusbt.data._statutory import TABLE
from nexusbt.execution._costs import CostRow, check_coverage
from nexusbt.execution._knobs import refuse_unapplied

if TYPE_CHECKING:
    from nexusbt.api._strategy import Strategy
    from nexusbt.config import Config
    from nexusbt.contracts import DecisionGrid
    from nexusbt.data import Snapshot
    from nexusbt.execution import SimConfig


#: The settings a thin backtest may be given at any value: those it applies, those the
#: loop's own refusal reads (`KNOBS`, `rounding`), and those that reach no result of it.
#: Any other setting given a value that is not its default stops the run: what is not
#: listed is never ignored in silence.
_TABLES = frozenset({
    "defaults", "sleeves", "markets", "runs", "settlement", "rounding",  # read, or fixed
    "evaluate", "gates", "report", "live", "validate", "ml", "preview", "compute",
    "benchmarks", "fx",  # of what a thin backtest does not compute
})  # fmt: skip
_KEYS = frozenset({
    "data.path", "data.root", "data.snapshot", "data.verify", "data.fallbacks", "data.pins",
    "data.history_mode", "split.segments", "split.default_segment",
    "portfolio.tiebreak", "account.cash_rate_bps", "account.cash_rate", "project.name",
    "research.family_id", "delisting.scenarios", "execution.intraday_proceeds",
}) | frozenset(_knobs.KNOBS)  # fmt: skip


def _refuse_unread(config: Config) -> None:
    changed = []
    for key in config.given:
        table, name = key.split(".", 1)
        if table in _TABLES or key in _KEYS:
            continue
        default = DEFAULTS[table][name]
        if isinstance(default, Each):  # "the same in every market"
            default = dict.fromkeys(config.markets, default.value)
        if plain(config.values[table][name]) != plain(default):
            changed.append(key)
    if changed:
        names = ", ".join(sorted(changed))
        raise NotImplementedError(f"backtest does not apply these settings yet: {names}")


@dataclass(frozen=True, slots=True)
class Prepared:
    """A backtest of one market, ready to start: `capital` in minor units, `pack` the rules
    pack the market runs under, `sim` and `fields` the manifest's, `user_functions` how many
    the strategy's universe and signal call."""

    config: Config
    snapshot: Snapshot
    market: str
    pack: Mapping[str, Any]
    capital: int
    grid: DecisionGrid
    knobs: SimConfig
    sim: Mapping[str, Any]
    fields: Mapping[str, Any]
    user_functions: int
    params: Mapping[str, Any]  # resolved, as given: `fields` holds them masked


def _user_functions(strategy: Strategy) -> int:
    """Each function once, however many terms call it or what keyword values they bind."""
    nodes = _pipeline._nodes([strategy.universe, strategy.signal])
    return len({term.function for term in nodes if term.op == "user"})


def _settings(
    strategy: Strategy, run: Sequence[tuple[Place, Mapping[str, Mapping[str, Any]]]]
) -> tuple[Config, Snapshot, list[str]]:
    """The settings of 3.11's places, the markets the strategy names (the run's is the first)
    and the snapshot they name, opened for `backtest` and for the first: E18 where it has no
    rules pack and `[markets] allow_untested` is off (4.4 step 4), and a `decimal_ratio` reads
    its rows alone. The file is the working folder's, in a rerun the one its `source/` keeps."""
    here = Path("nexusbt.toml") if Path("nexusbt.toml").is_file() else None
    path = _rerun.config_file() or here
    layers: dict[str, Any] = {"strategy": _inputs.strategy_layer(strategy),
                              "run": run}  # fmt: skip
    config = _load_layers(path, **layers)
    source = DataConfig.from_config(config)
    try:  # the market names, from tds.json alone: the open below checks the package
        declared = _snapshot_markets(config)
    except SnapshotError as unread:
        _rerun.not_opened(unread, source.path)
        raise
    markets = [""]
    if declared:  # a package that declares none fails the open's check
        config = _load_layers(path, markets=declared, **layers)
        named = cast("Snapshot", SimpleNamespace(markets=declared))
        markets = _inputs.markets_of(strategy, named, config)
        source = dataclasses.replace(DataConfig.from_config(config), markets=(markets[0],))
    needed = CapabilityRequest(frozenset({"backtest"}))
    exact = _rerun.ACTIVE is not None  # a rerun reads at least each file's sha256 (3.8)
    opened = _rerun.open_data(source, sha256=exact, required=needed)
    _rerun.check_snapshot(opened)
    return config, opened, markets


def _sleeve(config: Config, market: str) -> None:
    """3.11's rule for `[sleeves] weights` over the run's universe, its one market: E16
    where the weights leave it nothing, as where they leave the universe's markets nothing."""
    weights = config.values["sleeves"]["weights"]
    if weights is None:
        return
    places = config.given.get("sleeves.weights", ())
    place = places[-1][0] if places else Place.FILE
    code = _Code() if place is Place.FILE else _Code({"sleeves": {"weights": weights}}, place)
    universe = dict(config.values["defaults"], universe=market)
    values = dict(config.values) | {"defaults": universe}
    _sleeves(cast("dict[str, dict[str, Any]]", values), config.markets, code)


def _realistic_covered(config: Config, opened: Snapshot, market: str) -> None:
    """E23 for a `realistic` run: the shipped table's `verified` rows must cover the run's
    period in each of the market's price groups for commission on both sides and tax on a sale
    (5.6.8, 4.7; #1085 Decisions 12 and 14). A user table is refused later."""
    if config.values["costs"]["table"] != "default":
        return  # pragma: no cover - `_refuse_unread` stops a user table first (until it is read)
    calendar = opened.calendar(market)
    first, last = _inputs.period(config, calendar)
    start, end = (calendar.dates[r].astype("datetime64[D]").item() for r in (first, last))
    pack = load_pack((opened.markets[market].rules or "generic").split("@")[0])
    venues = pack.get("costs", {}).get("table_market_groups")
    named = [r["market"] for r in _resource(venues) if r["country"] == market] if venues else []
    rows = [
        CostRow(r["country"], r["market"], r["side"], r["component"], float(r["bps"]),
                float(r["min_amount"]), date.fromisoformat(r["valid_from"]),
                date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
                r["verified"] == "true")
        for r in _resource(TABLE)
    ]  # fmt: skip
    check_coverage(rows, market, list(dict.fromkeys(named)) or ["*"], start, end)


def _pack(market: str, rules: str | None) -> dict[str, Any]:
    """The rules pack the market runs under; the generic one has no minor unit yet."""
    found = load_pack((rules or "generic").split("@")[0])
    if "minor_unit" not in found["pack"]:
        raise NotImplementedError(f"market {market} under the generic pack: its minor unit")
    return found


def _capital(config: Config, minor_unit: int) -> int:
    """In minor units, rounded half up; past 2**53 a float no longer holds each of them."""
    unrounded = config.values["defaults"]["capital"] * 10**minor_unit
    if unrounded > 2**53:
        raise NotImplementedError("a capital past 2**53 minor units")
    amount = int(round_minor(unrounded))
    if amount < 1:
        raise NotImplementedError("a capital of less than one minor unit")
    return amount


def prepare(
    strategy: Strategy,
    given: Mapping[str, Mapping[str, Any]],
    params: Mapping[str, Any],
    *,
    place: Place = Place.BACKTEST,
    also: Mapping[str, Mapping[str, Any]] | None = None,
) -> Prepared:
    """`given` are `backtest()`'s settings, table → key → value, from `place`; `also` is the
    command line's `--set`s, a second layer of it. A base currency other than the market's
    stops: nothing converts yet."""
    layers = [(place, given), *([(place, also)] if also else [])]
    config, opened, markets = _settings(strategy, layers)
    market = markets[0]
    check_bps(config, markets)  # E16 first: a setting to fix, before what this version lacks
    knobs = _knobs.loop_knobs(config, market)
    outside = []
    if len(markets) > 1:
        rest = ", ".join(markets[1:])
        outside.append(("a second market", f"a second market is asked for ({rest}) but this"
                        f" version runs one market, {market}"))  # fmt: skip
    outside += [(f"Strategy {s}=", f"Strategy({s}=) is set but this version does not apply it")
                for s in ("costs", "execution") if getattr(strategy, s) is not None]  # fmt: skip
    realistic = knobs.cost_profile is CostProfilePolicy.REALISTIC
    # Decision 46: all of them, before the run; `realistic` after the rest (#1085 Decision 14)
    others = dataclasses.replace(knobs, cost_profile=CostProfilePolicy.NONE)
    refuse_unapplied(others if realistic else knobs, thin=True, also=outside)
    _refuse_unread(config)
    _sleeve(config, market)
    info = opened.markets[market]
    pack = _pack(market, info.rules)
    capital = _capital(config, int(pack["pack"]["minor_unit"]))
    base, currency = config.resolved["base_ccy"], info.currency
    if base != currency:
        raise NotImplementedError(
            f"a base currency other than the market's: base_ccy {base}, {market} trades in"
            f" {currency}; set base_ccy='{currency}'"
        )
    if realistic:
        _realistic_covered(config, opened, market)  # E23 names what the table lacks
        refuse_unapplied(knobs, thin=True)  # and a covered table: `realistic` is not built
    rows = _inputs.period(config, opened.calendar(market))
    grid = _inputs.decisions(strategy, opened, config, market, rows)
    _inputs._size(strategy, params)  # E16 for a name or a value that is no parameter's
    resolved = {name: params.get(name, p.default) for name, p in strategy.params.items()}
    sim = _record.sim_config(knobs, config, market)
    policies = opened._manifest.data.get("policies")
    probed = _user_functions(strategy)
    fields = _record.manifest_fields(config, sim, market, resolved, policies, user_functions=probed)
    held = json.loads(json.dumps(resolved, default=_record._scalar))  # a NumPy number's own
    return Prepared(config, opened, market, pack, capital, grid, knobs, sim, fields, probed, held)
