"""Spec 3.7, 5.1.3: the Strategy value, `nx.param` and the DecisionContext (T3.2a, #909)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

import pytest

import nexusbt as nx
from nexusbt import contracts
from nexusbt.factors import Returns

pytestmark = pytest.mark.unit

N = nx.param(20)
A = B = nx.param(5)


@dataclass(frozen=True)
class Cap:
    """A risk rule of these tests: a part with one parameter."""

    limit: Any

    def apply(self, targets: Any, inputs: Any) -> Any:
        return targets


@dataclass(frozen=True)
class Part:
    """Another rule, whose one field has the name the hash gives a part's class."""

    part: Any


class Side(Enum):
    X = "x"


class Other(Enum):
    X = "x"


def strategy(**slots: Any) -> nx.Strategy:
    given: dict[str, Any] = {"universe": nx.Price.close.latest > 0, "signal": Returns(126),
             "rebalance": nx.monthly(), "portfolio": nx.top(3)}  # fmt: skip
    return nx.Strategy(**(given | slots))


def test_param_name_inference() -> None:
    """3.7: without a name, a param takes the global variable of the module that built the
    strategy; a given name wins; two names for one param, no name, or one name for two
    params is `ConfigError`. The strategy's own name is that module's file name."""
    found = strategy(portfolio=nx.top(N), risk=Cap(N))  # one param in two places
    assert dict(found.params) == {"N": N}
    assert (found.params["N"].default, found.name) == (20, "test_strategy")
    named = nx.param(20, grid=[10, 20], name="n")
    assert named.grid == (10, 20)
    renamed = strategy(portfolio=nx.top(named), name="mine")
    assert (dict(renamed.params), renamed.name) == ({"n": named}, "mine")
    assert renamed.graph_hash != strategy(portfolio=nx.top(N)).graph_hash  # the name is read
    assert dict(strategy().params) == {}
    refused = {  # what, the layer's tail, fix: each error says its own way out
        "A": ("a param is held by 2 global variables: A, B",
              "global variables A, B hold one nx.param",
              "keep it in one of them, or name it: nx.param(5, name='A')"),
        "none": ("a param (default 7) has no name", "nx.param(7) with no name",
                 "name it, nx.param(7, name='n'), or keep it in a global variable of the module "
                 "that builds the strategy"),
        "N": ("two params are named 'N'", "two params named 'N'",
              "give one of them another name: nx.param(0.1, name='another_name')"),
    }  # fmt: skip
    slots: dict[str, dict[str, Any]] = {
        "A": {"portfolio": nx.top(A)}, "none": {"portfolio": nx.top(nx.param(7))},
        "N": {"portfolio": nx.top(N), "risk": Cap(nx.param(0.1, name="N"))},
    }  # fmt: skip
    for case, (what, tail, fix) in refused.items():
        with pytest.raises(nx.ConfigError) as raised:
            strategy(**slots[case])
        lines = str(raised.value).splitlines()
        assert re.fullmatch(r"ConfigError \[E16\] in test_strategy.py:\d+ Strategy test_strategy",
                            lines[0])  # fmt: skip
        assert lines[1:3] == [f"  layer  config — {tail}", f"  what   {what}"]
        assert lines[5] == f"  fix    {fix}"


def test_strategy_hash_includes_risk() -> None:
    """3.7: `graph_hash` reads the term graphs and the parameters of the parts, the risk rules
    in the order written among them; one rule is a list of one, None is no rule. The name and
    the hypothesis are not parts."""
    base, one, two = strategy(), Cap(0.1), Cap(0.2)
    assert strategy() == base
    assert hash(strategy()) == hash(base)
    assert strategy(risk=[]).graph_hash == base.graph_hash
    assert strategy(risk=one).risk == (one,)
    assert strategy(risk=one).graph_hash == strategy(risk=[one]).graph_hash != base.graph_hash
    assert strategy(risk=one).graph_hash != strategy(risk=two).graph_hash  # its parameter
    assert strategy(risk=[one, two]).graph_hash != strategy(risk=[two, one]).graph_hash
    others = [strategy(signal=Returns(21)), strategy(rebalance=nx.daily()),
              strategy(portfolio=nx.top(4)), strategy(universe=nx.Price.close.latest > 1),
              strategy(portfolio=nx.top(nx.param(3, name="n")))]  # fmt: skip
    assert len({s.graph_hash for s in [base, *others]}) == 6
    kinds = [Cap(0.1), Part(0.1), Cap(Side.X), Cap(Other.X), Cap("x")]  # the class is read
    assert len({strategy(risk=rule).graph_hash for rule in kinds}) == 5
    told = strategy(name="other", hypothesis="winners keep winning")
    assert told.graph_hash == base.graph_hash
    assert told != base
    with pytest.raises(TypeError, match="Strategy signal must be a Factor, not int"):
        strategy(signal=3)
    with pytest.raises(TypeError, match="a strategy part is a term, a frozen dataclass"):
        strategy(risk=object())


def test_decision_context_anchor_field() -> None:
    """5.1.3, INV-08: the DecisionContext has the spec's fields in its order, the anchor of
    the target-state recursion last and always said (None when the recursion is not used);
    two contexts that differ in the anchor alone are not the same value."""
    assert nx.DecisionContext is contracts.DecisionContext
    assert [f.name for f in dataclasses.fields(nx.DecisionContext)] == [
        "decision_id", "snapshot_id", "snapshot_semantic_hash", "sleeve_id", "calendar_id",
        "session_date", "decision_ts", "clock", "availability_policy", "scheduled",
        "anchor_decision_id",
    ]  # fmt: skip
    day, clock = dt.date(2019, 6, 28), "KR_close"
    said: dict[str, Any] = {"decision_id": f"KR:{day:%Y%m%d}:{clock}", "snapshot_id": "synth-0001",
            "snapshot_semantic_hash": "0" * 64, "sleeve_id": "KR", "calendar_id": "XKRX",
            "session_date": day, "decision_ts": dt.datetime(2019, 6, 28, 6, 30, tzinfo=dt.UTC),
            "clock": clock, "availability_policy": "ts_end", "scheduled": True}  # fmt: skip
    free = nx.DecisionContext(**said, anchor_decision_id=None)
    anchored = dataclasses.replace(free, anchor_decision_id="KR:20190131:KR_close")
    assert free.anchor_decision_id is None
    assert anchored != free
    assert dataclasses.replace(anchored, anchor_decision_id=None) == free
    with pytest.raises(TypeError, match="anchor_decision_id"):
        nx.DecisionContext(**said)
