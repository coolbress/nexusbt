"""What `nx.backtest` reads of a strategy and its project before a run (3.8, 3.11; T3.13c,
#919): the run's market and period, its decisions and the strategy's targets. What the thin
backtest does not do stops here; its E18s come with the refusals' pull request."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import numpy as np

from nexusbt import pipeline
from nexusbt.api import _pipeline
from nexusbt.config._places import Place
from nexusbt.contracts import ConfigError, DecisionGrid, FactorFrame, Param
from nexusbt.portfolio import build_targets

if TYPE_CHECKING:
    from nexusbt.api._strategy import Strategy
    from nexusbt.config import Config
    from nexusbt.contracts import SchemaRegistry, TargetFrame
    from nexusbt.data import Calendar, Snapshot


def strategy_layer(strategy: Strategy) -> dict[str, dict[str, Any]]:
    """The settings the strategy's arguments give, as 3.11's strategy layer."""
    for slot in ("costs", "execution"):
        if getattr(strategy, slot) is not None:
            raise NotImplementedError(f"a strategy with {slot}=")
    if strategy.sizing or strategy.risk or strategy.exits:
        raise NotImplementedError("a strategy with sizing=, risk= or exits=")
    tiebreak = strategy.portfolio.tiebreak
    return {} if tiebreak is None else {"portfolio": {"tiebreak": str(tiebreak)}}


def market_of(strategy: Strategy, snapshot: Snapshot, config: Config) -> str:
    """The one market the strategy's `universe=` names (3.7), `[defaults] universe`'s where it
    names none. A strategy of one market is `market_local` whatever the clock (5.1.3)."""
    nodes = _pipeline._nodes([strategy.universe])
    named = [m for t in nodes if t.op == "universe" for m in dict(t.params)["markets"]]
    named = named or config.values["defaults"]["universe"].split("+")
    markets = sorted(snapshot.markets) if "all" in named else sorted(set(named))
    if len(markets) != 1:
        raise NotImplementedError(f"a backtest of several markets: {', '.join(markets)}")
    return markets[0]


def period(config: Config, calendar: Calendar) -> tuple[int, int]:
    """The rows of the first and last session of the run: `[defaults] start` and `end` inside
    the segment (3.8). A `start` or `end` the command line or `backtest()` gave only narrows
    the segment: outside it is E16."""
    values = config.values
    name = values["split"]["default_segment"]
    low, high = ("start", "latest") if name == "all" else values["split"]["segments"][name]
    for key in ("start", "end"):
        places = config.given.get(f"defaults.{key}", ())
        day = values["defaults"][key]
        outside = day not in ("start", "latest") and not (
            (low == "start" or day >= low) and (high == "latest" or day <= high)
        )
        if places and places[-1][0] in (Place.CLI, Place.BACKTEST) and outside:
            raise ConfigError(
                what=f"{key} {day} is outside the segment {name}, {low} to {high}",
                where=f"argument {key}", why="start and end only narrow the segment (3.8)",
                fix="choose a day inside the segment, or another segment",
                more="spec 3.8", layer=f"config — argument {key}={day}",
            )  # fmt: skip
    dates = calendar.dates.astype("datetime64[D]")
    lows = [d for d in (values["defaults"]["start"], low) if d not in ("start", "latest")]
    highs = [d for d in (values["defaults"]["end"], high) if d not in ("start", "latest")]
    first = max(lows, default=str(dates[0]))
    last = min(highs, default=str(dates[-1]))
    row = int(np.searchsorted(dates, np.datetime64(first), "left"))
    end_row = int(np.searchsorted(dates, np.datetime64(last), "right")) - 1
    if row > end_row:
        return calendar.align(first, last)  # raises: E16, no session in the period
    # A day a person gave is aligned with its E9 notice (5.1.6); a default's is its session
    if "defaults.start" not in config.given:
        first = str(dates[row])
    if "defaults.end" not in config.given:
        last = str(dates[end_row])
    return calendar.align(first, last)


def decisions(strategy: Strategy, calendar: Calendar, market: str,
              rows: tuple[int, int], clock: str) -> DecisionGrid:  # fmt: skip
    """The schedule's decisions from `rows[0]` to `rows[1]`; none is E16 before the run, and
    no run is recorded (#919 Decisions, 27)."""
    first, last = rows
    found = strategy.rebalance.rows(calendar)
    found = found[(found >= first) & (found <= last)]
    days = calendar.dates.astype("datetime64[D]").tolist()
    if not found.size:
        start, end = days[first], days[last]
        raise ConfigError(
            what=f"no decision of the schedule from {start} to {end} in {market}",
            where="arguments start and end", why="a run starts at its first decision (5.6.9)",
            fix="choose a longer period or a schedule that decides in it",
            more="spec 5.6.9", layer=f"config — argument start={start}",
        )  # fmt: skip
    ready = calendar.ready[found].astype("datetime64[us]").tolist()
    return DecisionGrid(market, calendar.market, clock, days[first], days[last],
                        tuple(days[r] for r in found),
                        tuple(t.replace(tzinfo=dt.UTC) for t in ready))  # fmt: skip


def _size(strategy: Strategy, params: Mapping[str, Any]) -> int:
    """`top(n)`'s n: the `params` value of its `nx.param`, else its default. A name that is no
    parameter of the strategy is E16 (3.7)."""
    known = strategy.params
    for name, value in params.items():
        right = name in known and isinstance(value, int) and not isinstance(value, bool)
        if not right or value < 0:
            have = ", ".join(sorted(known)) or "none"
            what = f"{name} is not a parameter of {strategy.name}"
            if name in known:
                what = f"params: {name} = {value!r} is not a whole number of 0 or more"
            raise ConfigError(
                what=what, where="argument params",
                why="params sets the strategy's nx.param values by name (3.7)",
                fix=f"its parameters: {have}", more="spec 3.7 parameters",
                layer=f"config — argument params={dict(params)!r}",
            )  # fmt: skip
    n = strategy.portfolio.n
    if not isinstance(n, Param):
        return n
    name = next(k for k, p in known.items() if p is n)
    size: int = params.get(name, n.default)
    return size


def targets(strategy: Strategy, snapshot: Snapshot, config: Config, grid: DecisionGrid,
            params: Mapping[str, Any],
            registry: Callable[[Snapshot, Config], SchemaRegistry],
) -> tuple[TargetFrame, frozenset[tuple[str, str, str, int]]]:  # fmt: skip
    """The canonical targets of the grid's decisions, and the bars the read left out. Ties
    break by the settings' `[portfolio] tiebreak`, which holds the strategy's where it gives
    one (#908)."""
    n = _size(strategy, params)
    columns: dict[str, pipeline.Term] = {"score": strategy.signal, "universe": strategy.universe}
    result = _pipeline.run(
        pipeline.Pipeline(columns), start=grid.start, end=grid.end, freq=strategy.rebalance,
        markets=[grid.market], snapshot=snapshot, cfg=config, registry=registry,
    )  # fmt: skip
    rule = dataclasses.replace(
        strategy.portfolio, n=n, tiebreak=config.values["portfolio"]["tiebreak"]
    )
    found, _ = build_targets(FactorFrame(result.table), rule, grid)
    return found, result._dropped
