"""P-FUT, P-START and M-SCALE widened to what a backtest makes (spec 8.3, INV-02, INV-14,
INV-15; #922): the canonical targets, and for P-FUT the orders too. The M1 forms, over
`run_pipeline`'s table, are `test_pipeline_invariants.py`'s and `test_metamorphic.py`'s."""

from __future__ import annotations

import dataclasses
import datetime as dt
import shutil
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import nexusbt as nx
from nexusbt.accounting import AccountState
from nexusbt.api import _inputs, schema_registry
from nexusbt.api._prepare import prepare
from nexusbt.data import every, market_view
from nexusbt.execution import step_session
from nexusbt.execution._feed import Feed
from nexusbt.execution._simulate import weights
from nexusbt.factors import SMA, Returns
from nexusbt.testing.synth import make_snapshot
from property._future import cut_after
from property._pipelines import bits
from property._variants import rows_of, scale_prices

pytestmark = pytest.mark.property

CASES = settings(max_examples=5, deadline=None, suppress_health_check=[HealthCheck.too_slow])
#: Signals of degree 0 in an instrument's prices (M-SCALE's premise): returns and a ratio.
SIGNALS = {
    "returns5": Returns(5),
    "returns21": Returns(21),
    "trend": nx.Price.close.latest / SMA(10, inputs=[nx.Price.close]),
}


@pytest.fixture(scope="module", params=[(), ("late_bars",)], ids=["small", "late_bars"])
def root(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("synth") / "pkg"
    return make_snapshot(folder, preset="small", markets=("KR",), n_kr=8, degrade=request.param)


@contextmanager
def project(folder: Path) -> Iterator[None]:
    """Run in `folder` as a project of one research family, the run's warnings not shown."""
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (folder / "nexusbt.toml").write_text(family, encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch, warnings.catch_warnings():
        patch.chdir(folder)
        patch.delenv("NEXUSBT_DATA_ROOT", raising=False)
        warnings.simplefilter("ignore")
        yield


def strategy(signal: str) -> nx.Strategy:
    return nx.Strategy(universe=nx.universe("KR"), signal=SIGNALS[signal],
                       rebalance=nx.monthly(), portfolio=nx.top(3))  # fmt: skip


def given_(package: Path, start: dt.date, end: dt.date) -> dict[str, Any]:
    return {"defaults": {"start": start.isoformat(), "end": end.isoformat()},
            "data": {"path": str(package)}}  # fmt: skip


def targets(package: Path, folder: Path, asked: nx.Strategy, start: dt.date,
            end: dt.date) -> pa.Table:  # fmt: skip
    """The canonical targets `nx.backtest` would give its loop, without running the loop."""
    with project(folder):
        got = prepare(asked, given_(package, start, end), {})
        found, _ = _inputs.targets(
            asked, got.snapshot, got.config, got.grid, got.params, schema_registry
        )
    return found.table


def through(package: Path, folder: Path, signal: str, start: dt.date, end: dt.date,
            last: dt.date) -> tuple[pa.Table, list[tuple[Any, ...]], int]:  # fmt: skip
    """The targets of a run to `end`, its order table after the session `last`, that session's
    decision made, and `last`'s calendar position. The loop's own steps: `simulate` does not
    run the decision of a run's last session (5.6.14), which is the one at τ here."""
    asked = strategy(signal)
    with project(folder):
        got = prepare(asked, given_(package, start, end), {})
        found, _ = _inputs.targets(
            asked, got.snapshot, got.config, got.grid, got.params, schema_registry
        )
        view = market_view(got.snapshot, got.market, got.grid.start, got.grid.end)
        decided, feed = weights(found, view), Feed(view)
        state = AccountState.start(len(view.instruments), got.capital)
        stop = view.calendar.index(last)
        for t in range(view.first, stop + 1):
            result = step_session(state, feed.inputs(t, state, decided.get(t)), got.knobs)
            feed.seen(result)
            state = result.state
    # by instrument id: the longer run's market block may hold a name the shorter one's lacks
    names = [view.instruments[i] for i in state.order_instrument_idx.tolist()]
    orders = zip(state.order_eligible_from_session.tolist(), names, state.order_side.tolist(),
                 state.order_requested_qty.tolist(), state.order_decision_price.tolist(),
                 strict=True)  # fmt: skip
    return found.table, list(orders), stop


def sessions(package: Path) -> list[dt.date]:
    return sorted(r["session_date"] for r in rows_of(package, "calendar_sessions"))


def between(table: pa.Table, first: dt.date, last: dt.date) -> pa.Table:
    day = table["session_date"]
    kept = pc.and_(pc.greater_equal(day, pa.scalar(first, day.type)),
                   pc.less_equal(day, pa.scalar(last, day.type)))  # fmt: skip
    return table.filter(kept).sort_by([("decision_id", "ascending"),
                                       ("instrument_id", "ascending")])  # fmt: skip


@CASES
@given(signal=st.sampled_from(sorted(SIGNALS)), month=st.integers(3, 9))
def test_P_FUT_targets_and_orders(  # noqa: N802 - after spec 8.3's name
    signal: str, month: int, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """INV-02: a run on the package with the data after τ deleted (`cut_after`) has the same
    targets and the same orders, for every decision at or before τ, as a longer run on the
    whole package. τ is 07:00 UTC, after KR's close, on a month's last session of 2017, a
    decision's: no bar after the decision's own is there to be read."""
    days = sessions(root)
    start = dt.date(2017, 1, 2)
    end = max(d for d in days if d < dt.date(2017, month + 1, 1))
    later = next(d for d in days if d >= dt.date(2017, month + 2, 1))
    tmp = tmp_path_factory.mktemp("future")
    cut = shutil.copytree(root, tmp / "cut")
    try:
        cut_after(cut, dt.datetime.combine(end, dt.time(7), dt.UTC))
        whole, made, stop = through(root, tmp, signal, start, later, end)
        earlier, orders, _ = through(cut, tmp, signal, start, end, end)
        old = between(whole, start, end)
        assert end in old["session_date"].to_pylist()  # the decision at τ
        assert bits(between(earlier, start, end)) == bits(old)
        assert any(order[0] == stop + 1 for order in made)  # which made orders
        assert orders == made
    finally:
        shutil.rmtree(tmp)


@CASES
@given(signal=st.sampled_from(sorted(SIGNALS)), first=st.integers(0, 250),
       shift=st.sampled_from([1, 21, 252]),
       schedule=st.sampled_from([nx.monthly(), every(5, 2), every(13)]))  # fmt: skip
def test_P_START_targets(  # noqa: N802 - after spec 8.3's name
    signal: str, first: int, shift: int, schedule: Any, root: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:  # fmt: skip
    """INV-14: a run started 1, 21 or 252 sessions later has the same canonical targets, the
    target weights bit for bit, on every decision both runs have; monthly and `every(n)`."""
    days = [d for d in sessions(root) if d >= dt.date(2016, 1, 1)]
    start, moved, end = days[first], days[first + shift], dt.date(2019, 6, 28)
    tmp = tmp_path_factory.mktemp("start")
    asked = dataclasses.replace(strategy(signal), rebalance=schedule)
    whole = targets(root, tmp, asked, start, end)
    late = targets(root, tmp, asked, moved, end)
    old = between(whole, moved, end)
    assert old.num_rows > 0
    assert bits(between(late, moved, end)) == bits(old)


@CASES
@given(signal=st.sampled_from(sorted(SIGNALS)), name=st.integers(1, 8),
       k=st.sampled_from([2.0**-3, 2.0, 2.0**10]))  # fmt: skip
def test_M_SCALE_targets(  # noqa: N802 - after spec 8.3's name
    signal: str, name: int, k: float, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """INV-15: one instrument's raw prices times k and its volume by 1/k leave the canonical
    targets, selection and target weights, bit for bit."""
    tmp = tmp_path_factory.mktemp("scale")
    scaled = shutil.copytree(root, tmp / "pkg")
    try:
        scale_prices(scaled, f"KR:T{name:05d}", k)
        start, end = dt.date(2016, 1, 4), dt.date(2019, 6, 28)
        whole = targets(root, tmp, strategy(signal), start, end)
        assert whole.num_rows > 0
        assert bits(targets(scaled, tmp, strategy(signal), start, end)) == bits(whole)
    finally:
        shutil.rmtree(tmp)


def test_M_SCALE_targets_counterexample_price_level(  # noqa: N802 - after spec 8.3's name
    root: Path, tmp_path: Path
) -> None:
    """The premise broken: ranked by its price level, a name times 1024 is selected where it
    was not, or ranks above names it was below, and the targets differ."""
    scaled = shutil.copytree(root, tmp_path / "pkg")
    scale_prices(scaled, "KR:T00001", 2.0**10)
    asked = dataclasses.replace(strategy("returns5"), signal=nx.Price.close.latest)
    start, end = dt.date(2016, 1, 4), dt.date(2019, 6, 28)
    whole = targets(root, tmp_path, asked, start, end)
    assert bits(targets(scaled, tmp_path, asked, start, end)) != bits(whole)
