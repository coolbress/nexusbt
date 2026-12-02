"""What `nx.backtest` reads of the project before a run (T3.13c, #919). The decisions named
are #919's."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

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
    assert _inputs.markets_of(strategy(), snapshot, config) == ["KR"]
    # no universe node: [defaults] universe, "all" the snapshot's markets
    priced = strategy(universe=nx.Price.close.latest > 0)
    assert _inputs.markets_of(priced, snapshot, config) == ["KR"]
    # 3.6: a market the snapshot does not have is E16 with the markets present
    with pytest.raises(ConfigError, match="unknown market 'US'; snapshot markets: KR"):
        _inputs.markets_of(strategy(universe=nx.universe("US")), snapshot, config)
    both = cast(Snapshot, SimpleNamespace(markets={"US": None, "KR": None}))
    # several markets are named; the E18 for the second is `prepare`'s (Decision 46)
    assert _inputs.markets_of(strategy(universe=nx.universe("KR+US")), both, config) == ["KR", "US"]
    # one market of a snapshot of two, beside a clock of the other: no refusal (5.1.3)
    abroad = configured(tmp_path, '[defaults]\nclock = "US_close"\n', markets={"US": "USD"} | KR)
    assert _inputs.markets_of(strategy(), both, abroad) == ["KR"]
    assert _inputs.strategy_layer(strategy()) == {}
    by_id = strategy(portfolio=nx.top(2, tiebreak="id"))
    assert _inputs.strategy_layer(by_id) == {"portfolio": {"tiebreak": "id"}}
    with pytest.raises(NotImplementedError, match="a strategy with"):
        _inputs.strategy_layer(strategy(exits=("mine",)))
    assert _inputs.strategy_layer(strategy(costs="mine")) == {}  # `prepare`'s E18 (Decision 46)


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


def bounds(tmp_path: Path, snapshot: Snapshot, text: str,
           asked: Mapping[str, Any] | None = None) -> tuple[str, str]:  # fmt: skip
    calendar = snapshot.calendar("KR")
    days = calendar.dates.astype("datetime64[D]")
    first, last = _inputs.period(configured(tmp_path, text, asked), calendar)
    return str(days[first]), str(days[last])


def test_a_segments_bound_that_is_no_session_warns_of_nothing(
    tmp_path: Path, snapshot: Snapshot, recwarn: pytest.WarningsRecorder
) -> None:
    """2020-02-01 and 2020-03-29 are no sessions: the segment's, not the person's given days."""
    text = (
        '[split]\nsegments = {train = ["2020-02-01", "2020-03-29"]}\n'
        '[defaults]\nstart = "2020-01-02"\nend = "2020-05-29"\n'
    )
    assert bounds(tmp_path, snapshot, text) == ("2020-02-03", "2020-03-27")
    assert not recwarn.list


def test_all_is_the_union_of_the_segments(tmp_path: Path, snapshot: Snapshot) -> None:
    one = '[split]\ndefault_segment = "all"\nsegments = {a = ["2020-02-03", "2020-03-31"]'
    assert bounds(tmp_path, snapshot, one + "}\n") == ("2020-02-03", "2020-03-31")
    with pytest.raises(ConfigError, match="end 2020-05-29 is outside the segment all"):
        bounds(tmp_path, snapshot, one + "}\n", {"defaults": {"end": "2020-05-29"}})
    joined = one + ', b = ["2020-04-01", "2020-05-29"]}\n'
    assert bounds(tmp_path, snapshot, joined) == ("2020-02-03", "2020-05-29")
    gap = one + ', b = ["2020-05-04", "2020-05-29"]}\n'
    with pytest.raises(NotImplementedError, match="a gap between the segments"):
        bounds(tmp_path, snapshot, gap)
    # a bound inside the gap leaves one piece to run; as an argument it is outside the segment
    later = gap + '[defaults]\nstart = "2020-04-01"\n'
    assert bounds(tmp_path, snapshot, later) == ("2020-05-04", "2020-05-29")
    with pytest.raises(ConfigError, match="no KR session in the segment all"):
        bounds(tmp_path, snapshot, later + 'end = "2020-04-15"\n')
    with pytest.raises(ConfigError, match="start 2020-05-02 is outside the segment all"):
        bounds(tmp_path, snapshot, gap, {"defaults": {"start": "2020-05-02"}})
    with pytest.raises(NotImplementedError, match='a start = "latest" or an end'):
        bounds(tmp_path, snapshot, one + ', b = ["latest", "latest"]}\n')
    for word in ("latest", "start"):  # as both bounds, which the settings take
        with pytest.raises(NotImplementedError, match='a start = "latest" or an end'):
            bounds(tmp_path, snapshot, "", {"defaults": {"start": word, "end": word}})


def test_a_period_with_no_decision_is_refused(tmp_path: Path, snapshot: Snapshot) -> None:
    calendar = snapshot.calendar("KR")
    asked = {"defaults": {"start": "2020-01-06", "end": "2020-01-17"}}
    rows = _inputs.period(configured(tmp_path, asked=asked), calendar)
    with pytest.raises(ConfigError) as refused:  # Decision 27's words
        _inputs.decisions(strategy(), snapshot, configured(tmp_path), "KR", rows)
    text = str(refused.value)
    assert "no decision of the schedule from 2020-01-06 to 2020-01-17 in KR" in text
    assert "a run starts at its first decision (5.6.9)" in text
    assert "choose a longer period or a schedule that decides in it" in text
    every = strategy(rebalance=nx.daily())
    daily = _inputs.decisions(every, snapshot, configured(tmp_path), "KR", rows)
    assert (daily.calendar_id, daily.clock) == (calendar.calendar_id, "KR_close") == (
        "XKRX", "KR_close")  # fmt: skip
    assert (daily.start, daily.end, len(daily.session_dates)) == (
        dt.date(2020, 1, 6), dt.date(2020, 1, 17), 10)  # fmt: skip


def test_the_decision_id_carries_the_settings_clock(tmp_path: Path) -> None:
    """Decision 29's example: US alone on a snapshot of KR and US, the clock at its default,
    `KR_close`. The calendar and the time are US's; the id's name is the setting's."""
    root = make_snapshot(
        tmp_path / "two", preset="small", markets=("KR", "US"), n_kr=3, n_us=3,
        start=dt.date(2020, 1, 1), end=dt.date(2020, 3, 31),
    )  # fmt: skip
    both = open_data(DataConfig(path=root), required=CapabilityRequest(frozenset({"backtest"})))
    config = configured(tmp_path, markets={"US": "USD"} | KR)
    s = strategy(universe=nx.universe("US"))
    assert _inputs.markets_of(s, both, config) == ["US"]
    calendar = both.calendar("US")
    grid = _inputs.decisions(s, both, config, "US", _inputs.period(config, calendar))
    assert (grid.market, grid.calendar_id, grid.clock) == ("US", calendar.calendar_id, "KR_close")
    ready = calendar.ready[s.rebalance.rows(calendar)].tolist()
    assert [t.replace(tzinfo=None) for t in grid.decision_ts] == ready[: len(grid.decision_ts)]
    found, _ = _inputs.targets(s, both, config, grid, {}, schema_registry)
    assert found.coverage["decision_id"].to_pylist()[0] == "US:20200131:KR_close"


def decide(tmp_path: Path, snapshot: Snapshot, s: nx.Strategy, text: str = "",
           params: Mapping[str, Any] | None = None) -> Any:  # fmt: skip
    config = configured(tmp_path, text, strategy=_inputs.strategy_layer(s))
    calendar = snapshot.calendar("KR")
    rows = _inputs.period(config, calendar)
    grid = _inputs.decisions(s, snapshot, config, "KR", rows)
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
    three = {"n": np.int64(3)}  # NumPy's whole numbers are whole numbers
    assert len(picked(decide(tmp_path, snapshot, sized, params=three)[0])) == 3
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
