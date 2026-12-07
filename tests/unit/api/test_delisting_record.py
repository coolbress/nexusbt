"""Spec 5.6.13 and #1084 Decisions 2 and 3: a run records each policy id its held exits took
with its usage count, `engine_assumption` where the range was the engine's, and says which end
of it the engine assumed. The package has no `delistings` (4.5 F-13), so its one KR exit's row
has no range and no `policy_id`."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

import pytest

import nexusbt as nx
from nexusbt.api._record import delisting_policies
from nexusbt.api._run import run_backtest
from nexusbt.contracts import DelistingPolicy, TerminalRule, UnknownInclusionPolicy
from nexusbt.contracts._terminal import ENGINE_ASSUMPTION, policy_source
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """KR:T00006 leaves on 2015-11-18 with no delistings row."""
    return make_snapshot(tmp_path_factory.mktemp("exits") / "data", preset="small",
                         markets=("KR",), n_kr=6, degrade=["no_delistings"])  # fmt: skip


def held_into_exit(package: Path, folder: Path, patch: pytest.MonkeyPatch, policy: str) -> Any:
    """A daily run holding all six names over November 2015 under `[delisting] policy`."""
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (folder / "nexusbt.toml").write_text(family, encoding="utf-8")
    patch.chdir(folder)
    patch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    every = nx.top(nx.param(6, name="n"))
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=every)  # fmt: skip
    given = {"defaults": {"start": "2015-11-02", "end": "2015-11-30"},
             "data": {"path": str(package)}, "delisting": {"policy": policy}}  # fmt: skip
    with warnings.catch_warnings():  # E30s: F-13, the data root, `retention`
        warnings.simplefilter("ignore")
        return run_backtest(strategy, given, {"n": 6})


@pytest.mark.parametrize(("policy", "end"), [("lo", "ret_lo = -1"), ("hi", "ret_hi = 0")])
def test_a_range_the_engine_assumed_is_recorded_as_its_own(
    package: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, end: str
) -> None:
    done = held_into_exit(package, tmp_path, monkeypatch, policy)
    assert done.manifest["policies"]["delisting"] == {"policy_ids": {"engine_assumption": 1}}
    said = [s for s in done.manifest["assumptions"] if "exits" in s]
    assert said == [f"held exits valued at the engine's assumed {end}, not a producer's: 1"]


def test_an_exit_valued_by_no_rule_records_no_policy(
    package: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = held_into_exit(package, tmp_path, monkeypatch, "observed_only")
    assert done.manifest["policies"]["delisting"] is None
    assert not [s for s in done.manifest["assumptions"] if "exits" in s]


def row(status: str, **given: Any) -> dict[str, Any]:
    return {"exit_value_status": status, "ret_lo": None, "ret_hi": None, "ret_policy": None,
            "policy_id": None} | given  # fmt: skip


@pytest.mark.parametrize(("delisting", "policy", "source"), [
    (row("observed", policy_id="p1"), "lo", (None, None)),  # an observed value: no rule's
    (row("observed", policy_id="p1"), "last_price", (None, None)),  # its 0, no rule's
    (row("unobserved"), "observed_only", (None, None)),
    (row("unobserved"), "lo", (ENGINE_ASSUMPTION, "ret_lo")),
    (row("unobserved", ret_lo=-0.4, policy_id="p1"), "hi", (ENGINE_ASSUMPTION, "ret_hi")),
    (row("unobserved", ret_lo=-0.4, policy_id="p1"), "lo", ("p1", None)),  # the end given
    (row("estimated", ret_lo=-0.5, ret_hi=0.0, policy_id="p2"), "hi", ("p2", None)),
    (row("unobserved", ret_policy=-0.3, policy_id="p3"), "observed_then_policy", ("p3", None)),
    (row("unobserved", ret_policy=-0.3), "observed_then_policy", (None, None)),  # unnamed
])  # fmt: skip
def test_policy_source(delisting: dict[str, Any], policy: str,
                       source: tuple[str | None, str | None]) -> None:  # fmt: skip
    rule = TerminalRule(DelistingPolicy(policy), UnknownInclusionPolicy.CONSERVATIVE)
    assert policy_source(delisting, rule) == source


def test_counts_and_sentences() -> None:
    ids = {ENGINE_ASSUMPTION: 2, "exit-value-v1": 3}
    assert delisting_policies(ids, {"ret_hi": 2}) == (
        {"policy_ids": {"engine_assumption": 2, "exit-value-v1": 3}},
        ["held exits valued at the engine's assumed ret_hi = 0, not a producer's: 2"])  # fmt: skip
    assert delisting_policies({}, {}) == (None, [])
