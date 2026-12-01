"""What `nx.backtest` reads of the project before a run (T3.13c, #919). The decisions named
are #919's."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.compute as pc
import pytest

import nexusbt as nx
from nexusbt.api import _inputs, schema_registry
from nexusbt.api._rerun import open_data
from nexusbt.config import Config, _load_layers
from nexusbt.config._places import Place
from nexusbt.contracts import ConfigError
from nexusbt.data import CapabilityRequest, DataConfig, Snapshot
from nexusbt.factors import AverageDollarVolume
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit

KR = {"KR": "KRW"}


def configured(
    tmp_path: Path, text: str = "", asked: Mapping[str, Any] | None = None, **more: Any
) -> Config:
    (path := tmp_path / "nexusbt.toml").write_text(text, encoding="utf-8")
    run = [(Place.BACKTEST, asked or {})]
    return _load_layers(path, run=run, markets=more.pop("markets", KR), **more)


def strategy(**more: Any) -> nx.Strategy:
    slots: dict[str, Any] = {
        "universe": nx.universe("KR"), "signal": nx.Price.close.latest,
        "rebalance": nx.monthly(), "portfolio": nx.top(2),
    }  # fmt: skip
    return nx.Strategy(**slots | more)


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory: pytest.TempPathFactory) -> Snapshot:
    root = make_snapshot(
        tmp_path_factory.mktemp("inputs"), preset="small", markets=("KR",), n_kr=4,
        start=dt.date(2020, 1, 1), end=dt.date(2020, 6, 30),
    )  # fmt: skip
    return open_data(DataConfig(path=root), required=CapabilityRequest(frozenset({"backtest"})))


def test_the_runs_market_and_what_the_thin_backtest_does_not_do(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    config = configured(tmp_path)
    assert _inputs.market_of(strategy(), snapshot, config) == "KR"
    # no universe node: [defaults] universe, "all" the snapshot's markets
    priced = strategy(universe=nx.Price.close.latest > 0)
    assert _inputs.market_of(priced, snapshot, config) == "KR"
    abroad = configured(tmp_path, markets={"US": "USD"} | KR)
    with pytest.raises(NotImplementedError, match="several markets: KR, US"):
        _inputs.market_of(strategy(universe=nx.universe("KR+US")), snapshot, abroad)
    # one market is market_local whatever the clock, here KR_close (5.1.3)
    assert abroad.values["defaults"]["clock"] == "KR_close"
    assert _inputs.market_of(strategy(universe=nx.universe("US")), snapshot, abroad) == "US"
    assert _inputs.strategy_layer(strategy()) == {}
    by_id = strategy(portfolio=nx.top(2, tiebreak="id"))
    assert _inputs.strategy_layer(by_id) == {"portfolio": {"tiebreak": "id"}}
    for slot in ({"costs": "mine"}, {"exits": ("mine",)}):
        with pytest.raises(NotImplementedError, match="a strategy with"):
            _inputs.strategy_layer(strategy(**slot))


def test_the_period_is_the_settings_inside_the_segment(
    tmp_path: Path, snapshot: Snapshot, recwarn: pytest.WarningsRecorder
) -> None:
    calendar = snapshot.calendar("KR")
    days = calendar.dates.astype("datetime64[D]").tolist()
    assert _inputs.period(configured(tmp_path), calendar) == (0, len(days) - 1)
    assert not recwarn.list  # a default's 1995-01-01 and the segment's end warn of nothing
    ends = '[split]\nsegments = {train = ["start", "2020-03-31"]}\n'
    first, last = _inputs.period(configured(tmp_path, ends), calendar)
    assert (first, days[last]) == (0, dt.date(2020, 3, 31))
    asked = {"defaults": {"start": "2020-02-03", "end": "2020-03-13"}}
    first, last = _inputs.period(configured(tmp_path, ends, asked), calendar)
    assert (days[first], days[last]) == (dt.date(2020, 2, 3), dt.date(2020, 3, 13))
    with pytest.raises(ConfigError, match="end 2020-05-29 is outside the segment train"):
        _inputs.period(configured(tmp_path, ends, {"defaults": {"end": "2020-05-29"}}), calendar)
    # the file's end past the segment's only meets it
    wide = ends + '[defaults]\nend = "2020-05-29"\n'
    assert days[_inputs.period(configured(tmp_path, wide), calendar)[1]] == dt.date(2020, 3, 31)
    # a day a person gave before the data keeps its E9; the default end beside it warns of none
    early = configured(tmp_path, asked={"defaults": {"start": "2019-12-30"}})
    with pytest.warns(UserWarning, match="start 2019-12-30 is not a KR session") as said:
        assert _inputs.period(early, calendar)[0] == 0
    assert len(said) == 1


def test_a_period_with_no_decision_is_refused(tmp_path: Path, snapshot: Snapshot) -> None:
    calendar = snapshot.calendar("KR")
    asked = {"defaults": {"start": "2020-01-06", "end": "2020-01-17"}}
    rows = _inputs.period(configured(tmp_path, asked=asked), calendar)
    with pytest.raises(ConfigError) as refused:  # Decision 27's words
        _inputs.decisions(strategy(), calendar, "KR", rows, "KR_close")
    text = str(refused.value)
    assert "no decision of the schedule from 2020-01-06 to 2020-01-17 in KR" in text
    assert "a run starts at its first decision (5.6.9)" in text
    assert "choose a longer period or a schedule that decides in it" in text
    daily = _inputs.decisions(strategy(rebalance=nx.daily()), calendar, "KR", rows, "KR_close")
    assert (daily.start, daily.end, len(daily.session_dates)) == (
        dt.date(2020, 1, 6), dt.date(2020, 1, 17), 10)  # fmt: skip


def decide(tmp_path: Path, snapshot: Snapshot, s: nx.Strategy, text: str = "",
           params: Mapping[str, Any] | None = None) -> Any:  # fmt: skip
    config = configured(tmp_path, text, strategy=_inputs.strategy_layer(s))
    calendar = snapshot.calendar("KR")
    rows = _inputs.period(config, calendar)
    grid = _inputs.decisions(s, calendar, "KR", rows, "KR_close")
    found, _ = _inputs.targets(s, snapshot, config, grid, params or {}, schema_registry)
    return found, grid


def test_targets_take_the_params_and_the_projects_tie_break(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    tied = strategy(signal=nx.Price.close.latest * 0, portfolio=nx.top(1))  # every name ties
    found, grid = decide(tmp_path, snapshot, tied)
    # January to May: June's end is the data's last day, which the calendar cannot settle (3.7)
    assert found.coverage.num_rows == len(grid.session_dates) == 5

    def picked(frame: Any) -> list[str]:
        first = pc.equal(frame.table["session_date"], grid.session_dates[0])
        return sorted(frame.table.filter(first)["instrument_id"].to_pylist())

    # #908: the project's tiebreak = "id" reaches build_targets, which defaults to the hash
    by_id, _ = decide(tmp_path, snapshot, tied, '[portfolio]\ntiebreak = "id"\n')
    assert picked(by_id) == ["KR:T00001"]
    assert picked(found) != picked(by_id)
    # the strategy's own wins over the file (3.11)
    own = strategy(signal=nx.Price.close.latest * 0, portfolio=nx.top(1, tiebreak="hash"))
    mine, _ = decide(tmp_path, snapshot, own, '[portfolio]\ntiebreak = "id"\n')
    assert picked(mine) == picked(found)
    size = nx.param(2, name="n")
    sized = strategy(portfolio=nx.top(size))
    assert len(picked(decide(tmp_path, snapshot, sized, params={"n": 3})[0])) == 3
    for params, said in (({"m": 3}, "m is not a parameter of"), ({"n": -1}, "n = -1 is not")):
        with pytest.raises(ConfigError, match=said):
            decide(tmp_path, snapshot, sized, params=params)


def test_dollar_volume_has_values_on_a_snapshot_opened_for_backtest(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    """The F-18 note (#667): F-18 is retired (#705), and nothing is NaN or 0 for its want."""
    s = strategy(signal=AverageDollarVolume(5))
    found, _ = decide(tmp_path, snapshot, s)
    scores = found.table["score"].to_numpy()
    assert len(scores) == 2 * 5  # two names at each of the five months' ends
    assert np.isfinite(scores).all()
    assert (scores > 0).all()
