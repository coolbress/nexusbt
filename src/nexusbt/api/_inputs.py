"""What `nx.backtest` reads of a strategy and its project before a run (3.8, 3.11; T3.13c,
#919): the run's market and period, its decisions and the strategy's targets. What the thin
backtest does not do stops here; its E18s come with the refusals' pull request."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from numbers import Integral
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa

from nexusbt import pipeline
from nexusbt.api import _pipeline
from nexusbt.config._places import Place
from nexusbt.contracts import ID_COLUMN, ConfigError, DecisionGrid, FactorFrame, Param
from nexusbt.data import decision_grid
from nexusbt.portfolio import build_targets

if TYPE_CHECKING:
    from nexusbt.api._strategy import Strategy
    from nexusbt.config import Config
    from nexusbt.contracts import SchemaRegistry, TargetFrame
    from nexusbt.data import Calendar, Snapshot


def strategy_layer(strategy: Strategy) -> dict[str, dict[str, Any]]:
    """The settings the strategy's arguments give, as 3.11's strategy layer."""
    if strategy.sizing or strategy.risk or strategy.exits:
        raise NotImplementedError("a strategy with sizing=, risk= or exits=")
    tiebreak = strategy.portfolio.tiebreak
    return {} if tiebreak is None else {"portfolio": {"tiebreak": str(tiebreak)}}


def markets_of(strategy: Strategy, snapshot: Snapshot, config: Config) -> list[str]:
    """The markets the strategy's `universe=` names (3.7), `[defaults] universe`'s where it
    names none. A strategy of one market is `market_local` whatever the clock (5.1.3); more
    than one is E18 with the rest of what the thin backtest does not do (Decision 46)."""
    nodes = _pipeline._nodes([strategy.universe])
    _pipeline._known_markets(nodes, snapshot)
    named = [m for t in nodes if t.op == "universe" for m in dict(t.params)["markets"]]
    named = named or config.values["defaults"]["universe"].split("+")
    return sorted(snapshot.markets) if "all" in named else sorted(set(named))


def period(config: Config, calendar: Calendar) -> tuple[int, int]:
    """The rows of the first and last session of the run: `[defaults] start` and `end` met
    with the segment (3.8), `all` the union of the segments (6.1). A `start` or `end` the
    command line or `backtest()` gave only narrows the segment: outside it is E16."""
    values = config.values
    asked = values["defaults"]
    name, segments = values["split"]["default_segment"], values["split"]["segments"]
    parts = list(segments.values()) if name == "all" else [segments[name]]
    reversed_word = any(low == "latest" or high == "start" for low, high in parts)
    if reversed_word or asked["start"] == "latest" or asked["end"] == "start":
        raise NotImplementedError('a start = "latest" or an end = "start"')
    said = " and ".join(f"{low} to {high}" for low, high in parts)
    for key in ("start", "end"):
        places = config.given.get(f"defaults.{key}", ())
        day = asked[key]
        outside = day not in ("start", "latest") and not any(
            (low == "start" or day >= low) and (high == "latest" or day <= high)
            for low, high in parts
        )
        if places and places[-1][0] in (Place.CLI, Place.BACKTEST) and outside:
            raise ConfigError(
                what=f"{key} {day} is outside the segment {name}, {said}",
                where=f"argument {key}", why="start and end only narrow the segment (3.8)",
                fix="choose a day inside the segment, or another segment",
                more="spec 3.8", layer=f"config — argument {key}={day}",
            )  # fmt: skip
    dates = calendar.dates.astype("datetime64[D]")
    first = str(dates[0]) if asked["start"] == "start" else asked["start"]
    last = str(dates[-1]) if asked["end"] == "latest" else asked["end"]
    row = int(np.searchsorted(dates, np.datetime64(first), "left"))
    end_row = int(np.searchsorted(dates, np.datetime64(last), "right")) - 1
    covered = np.zeros(len(dates), bool)
    for part_low, part_high in parts:
        inside = np.ones(len(dates), bool)
        if part_low not in ("start", "latest"):
            inside &= dates >= np.datetime64(part_low)
        if part_high not in ("start", "latest"):
            inside &= dates <= np.datetime64(part_high)
        covered |= inside
    run = row + np.flatnonzero(covered[row : end_row + 1])
    if not run.size:
        raise ConfigError(
            what=f"no {calendar.market} session in the segment {name}, {said}, from"
            f" {first} to {last}",
            where="arguments start and end", why="a run needs one session or more (5.1.6)",
            fix="choose a period inside the segment, or another segment",
            more="spec 5.1.6", layer=f"config — argument start={first}",
        )  # fmt: skip
    if run[-1] - run[0] + 1 != run.size:
        raise NotImplementedError("a period across a gap between the segments of 'all'")
    # A person's day that bounds the run is aligned with its E9 notice (5.1.6); where the
    # segment or a default bounds it, its session is taken as it is
    if "defaults.start" not in config.given or run[0] != row:
        first = str(dates[run[0]])
    if "defaults.end" not in config.given or run[-1] != end_row:
        last = str(dates[run[-1]])
    return calendar.align(first, last)


def decisions(
    strategy: Strategy, snapshot: Snapshot, config: Config, market: str, rows: tuple[int, int]
) -> DecisionGrid:
    """The schedule's decisions from `rows[0]` to `rows[1]` on the market's own calendar
    (5.1.3); none is E16 before the run, and no run is recorded (#919 Decisions, 27). The
    grid's `clock`, and so each `decision_id`, is the settings' resolved one, as the manifest
    fixes it, also where it names another market's close (29)."""
    days = snapshot.calendar(market).dates.astype("datetime64[D]").tolist()
    start, end = days[rows[0]], days[rows[1]]
    grid = decision_grid(snapshot, strategy.rebalance, start, end, clock=f"{market}_close")
    if not grid.session_dates:
        raise ConfigError(
            what=f"no decision of the schedule from {start} to {end} in {market}",
            where="arguments start and end", why="a run starts at its first decision (5.6.9)",
            fix="choose a longer period or a schedule that decides in it",
            more="spec 5.6.9", layer=f"config — argument start={start}",
        )  # fmt: skip
    return dataclasses.replace(grid, clock=config.values["defaults"]["clock"])


def _size(strategy: Strategy, params: Mapping[str, Any]) -> int:
    """`top(n)`'s n: the `params` value of its `nx.param`, else its default. A name that is no
    parameter of the strategy is E16 (3.7)."""
    known = strategy.params
    for name, value in params.items():
        right = name in known and isinstance(value, Integral) and not isinstance(value, bool)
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
    return int(params.get(name, n.default))


def targets(strategy: Strategy, snapshot: Snapshot, config: Config, grid: DecisionGrid,
            params: Mapping[str, Any],
            registry: Callable[[Snapshot, Config], SchemaRegistry],
            members: set[str] | None = None, lag: int = 0,
) -> tuple[TargetFrame, frozenset[tuple[str, str, str, int]]]:  # fmt: skip
    """The canonical targets of the grid's decisions, and the bars the read left out. Ties
    break by the settings' `[portfolio] tiebreak`, which holds the strategy's where it gives
    one (#908). `members`, where given, is filled with the instruments the universe held at
    any decision (5.7's `u`). `lag` is `information_lag_sessions` (5.6.15)."""
    n = _size(strategy, params)
    columns: dict[str, pipeline.Term] = {"score": strategy.signal, "universe": strategy.universe}
    result = _pipeline.run(
        pipeline.Pipeline(columns), start=grid.start, end=grid.end, freq=strategy.rebalance,
        markets=[grid.market], snapshot=snapshot, cfg=config, registry=registry, lag=lag,
    )  # fmt: skip
    rule = dataclasses.replace(
        strategy.portfolio, n=n, tiebreak=config.values["portfolio"]["tiebreak"]
    )
    found, _ = build_targets(FactorFrame(result.table), rule, grid)
    if lag:  # a decision with no candidate is a decision still, which selects nothing (5.6.15)
        found = _every_decision(found, grid)
    if members is not None:
        held = result.table.filter(result.table["universe"])
        members.update(held[ID_COLUMN].to_pylist())
    return found, result._dropped


def _every_decision(found: TargetFrame, grid: DecisionGrid) -> TargetFrame:
    """`found` with a `coverage` row for every decision of the grid."""
    tied = dict(zip(found.coverage["decision_id"].to_pylist(),
                    found.coverage["n_tied_at_cutoff"].to_pylist(), strict=True))  # fmt: skip
    every = (f"{grid.market}:{day:%Y%m%d}:{grid.clock}" for day in grid.session_dates)
    ids = sorted({*tied, *every})
    counts = pa.array([tied.get(i, 0) for i in ids], pa.int32())
    coverage = pa.table({"decision_id": pa.array(ids, pa.string()), "n_tied_at_cutoff": counts})
    return dataclasses.replace(found, coverage=coverage)
