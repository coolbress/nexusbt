"""3.7 `nx.Strategy`, a value object of its slots, and `nx.param` (T3.2a, #909)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from nexusbt import pipeline
from nexusbt.contracts import ConfigError, Param
from nexusbt.data import Schedule

if TYPE_CHECKING:
    from nexusbt.portfolio import PortfolioRule
    from nexusbt.risk import RiskRule, Sizer

#: The slots `graph_hash` reads, in 3.7's order; `hypothesis` and `name` are not parts.
_SLOTS = ("universe", "signal", "rebalance", "portfolio", "sizing", "risk", "costs",
          "execution", "exits")  # fmt: skip


def param[T](default: T, *, grid: Sequence[T] | None = None, name: str | None = None) -> Param[T]:
    """3.7: a value set by `params={"n": 20}`, `--set n=20` or `nx.sweep`, `default` otherwise."""
    return Param(default, None if grid is None else tuple(grid), name)


@dataclass(frozen=True, slots=True, kw_only=True, eq=False)
class Strategy:
    """3.7: the parts of a strategy, as a value. `risk`, `sizing` and `exits` are kept as
    tuples in the order written (one rule is a list of one, None an empty one). `params` are
    the strategy's `nx.param` values by name; `graph_hash` is the structural hash of the term
    graphs and the parameters of the parts. `name` is by default the file name of the module
    that builds it, without its suffix (`interactive` when there is no file)."""

    universe: pipeline.Filter
    signal: pipeline.Factor
    rebalance: Schedule
    portfolio: PortfolioRule
    sizing: Sizer | Sequence[Sizer] | None = None
    risk: RiskRule | Sequence[RiskRule] | None = None
    costs: object | None = None  # `CostModel`; the types of these three come with their tickets
    execution: object | None = None
    exits: Sequence[object] = ()
    hypothesis: str | None = None
    name: str | None = None
    params: Mapping[str, Param[Any]] = field(init=False)
    graph_hash: str = field(init=False)

    def __post_init__(self) -> None:
        from nexusbt.portfolio import PortfolioRule  # at `import nexusbt`: 3.1's `nx.portfolio`

        kinds = {"universe": pipeline.Filter, "signal": pipeline.Factor, "rebalance": Schedule,
                 "portfolio": PortfolioRule}  # fmt: skip
        for slot, kind in kinds.items():
            if not isinstance(getattr(self, slot), kind):
                given = type(getattr(self, slot)).__name__
                raise TypeError(f"Strategy {slot} must be a {kind.__name__}, not {given}")
        for slot in ("sizing", "risk", "exits"):
            given = getattr(self, slot)
            listed = () if given is None else given if isinstance(given, list | tuple) else (given,)
            object.__setattr__(self, slot, tuple(listed))
        caller = sys._getframe(2)  # the caller of the generated `__init__`
        module = caller.f_globals
        if self.name is None:
            file = module.get("__file__")
            object.__setattr__(self, "name", Path(file).stem if file else "interactive")
        slots = [getattr(self, slot) for slot in _SLOTS]
        found: list[Param[Any]] = []
        _key(slots, {}, found)
        at = f"{Path(caller.f_code.co_filename).name}:{caller.f_lineno}"
        names = _names(found, module, (at, f"Strategy {self.name}"))
        text = json.dumps(_key(slots, names, []), sort_keys=True)
        params = {names[id(p)]: p for p in found}
        object.__setattr__(self, "params", MappingProxyType(params))
        object.__setattr__(self, "graph_hash", hashlib.sha256(text.encode()).hexdigest())

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Strategy) and self._value() == other._value()

    def __hash__(self) -> int:
        return hash(self._value())

    def _value(self) -> tuple[str, str | None, str | None]:
        return self.graph_hash, self.name, self.hypothesis


def _key(part: object, names: Mapping[int, str], found: list[Param[Any]]) -> Any:
    """What `graph_hash` reads of a slot's value: a term's structural hash, a part's class and
    fields, a param's name (from `names`, by `id`) and default. The params met go to `found`."""
    if isinstance(part, pipeline.Term):
        return {"term": pipeline.graph_hash(part)}
    if isinstance(part, Param):
        found.append(part)
        return {"param": names.get(id(part)), "default": _key(part.default, names, found)}
    kind = f"{type(part).__module__}.{type(part).__qualname__}"
    if isinstance(part, Enum):
        return {"enum": kind, "value": part.value}
    if dataclasses.is_dataclass(part) and not isinstance(part, type):
        fields = {f.name: _key(getattr(part, f.name), names, found)
                  for f in dataclasses.fields(part)}  # fmt: skip
        return {"part": kind, "fields": fields}
    if isinstance(part, list | tuple):
        return [_key(p, names, found) for p in part]
    if part is None or isinstance(part, bool | int | float | str):
        return part
    what = type(part).__name__
    raise TypeError(f"a strategy part is a term, a frozen dataclass or a plain value, not {what}")


def _names(
    params: Sequence[Param[Any]], module: Mapping[str, object], said: tuple[str, str]
) -> dict[int, str]:
    """3.7: a param's name is the one given, else the global variable of `module`, the module
    that builds the strategy, that holds it; E16 when that is not one name, or two params
    take the same name. `said` is the error's header: where the strategy is built, and it."""
    names: dict[int, str] = {}
    for p in params:
        if id(p) in names:  # one param in two places
            continue
        held = [p.name] if p.name else sorted(k for k, v in module.items() if v is p)
        default, both = repr(p.default), ", ".join(held)
        if len(held) > 1:
            what = f"a param is held by {len(held)} global variables: {both}"
            tail = f"global variables {both} hold one nx.param"
            fix = f"keep it in one of them, or name it: nx.param({default}, name={held[0]!r})"
        elif not held:
            what = f"a param (default {default}) has no name"
            tail = f"nx.param({default}) with no name"
            fix = (f"name it, nx.param({default}, name='n'), or keep it in a global variable of "
                   "the module that builds the strategy")  # fmt: skip
        elif held[0] in names.values():
            what, tail = f"two params are named {held[0]!r}", f"two params named {held[0]!r}"
            fix = f"give one of them another name: nx.param({default}, name='another_name')"
        else:
            names[id(p)] = held[0]
            continue
        raise ConfigError(
            what=what, where="the strategy's params", fix=fix, more="spec 3.7 parameters",
            why="a run sets a param by its one name: params={'n': 20}, --set n=20, nx.sweep (3.7)",
            layer=f"config — {tail}", at=said[0], subject=said[1],
        )  # fmt: skip
    return names
