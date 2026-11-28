"""Spec 3.6: `nx.universe("KR")`, the instruments of a market listed each session (T2.4a, #906).

`tiny` lists `T00001`..`T00005` of each market from its first session and `T00006` from
2020-02-18; none is delisted.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.data import Snapshot
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit
LATE = dt.date(2020, 2, 18)


@pytest.fixture(scope="module")
def tiny(tmp_path_factory: pytest.TempPathFactory) -> Snapshot:
    return nx.open(make_snapshot(tmp_path_factory.mktemp("tiny") / "pkg", preset="tiny"))


def members(tiny: Snapshot, spec: str, **more: nx.Term) -> dict[tuple[str, dt.date], set[str]]:
    """The instruments `nx.universe(spec)` is true at, by market and session, on two sessions
    either side of `T00006`'s listing; `more` are other columns of the same pipeline."""
    found = nx.run_pipeline(nx.Pipeline({"in": nx.universe(spec), **more}), start="2020-02-14",
                            end="2020-02-19", snapshot=tiny).table  # fmt: skip
    assert found["in"].null_count == 0  # a listed cell is in or out, never unknown
    cells: dict[tuple[str, dt.date], set[str]] = {}
    for row in found.to_pylist():
        cells.setdefault((row["market"], row["session_date"]), set())
        if row["in"]:
            cells[row["market"], row["session_date"]].add(row["instrument_id"])
    return cells


def test_listed_that_session(tiny: Snapshot) -> None:
    """3.6: a session's universe is the market's instruments listed that session, read from
    that session's listing alone (INV-01): `T00006` is in from its listing day, not before.
    Another market's instruments are out; `+` joins markets and `all` is every market. The
    universe does not depend on the other columns (M-DUMMY), and narrows a rank as a mask."""
    korea = members(tiny, "KR")
    five = {f"KR:T0000{n}" for n in range(1, 6)}
    assert korea["KR", dt.date(2020, 2, 17)] == five
    assert korea["KR", LATE] == five | {"KR:T00006"}
    assert all(not ids for (market, _), ids in korea.items() if market == "US")
    both = members(tiny, "US+KR")
    assert both == members(tiny, "all") == members(tiny, "KR+US")
    assert {len(ids) for (_, day), ids in both.items() if day >= LATE} == {6}
    assert members(tiny, "KR", other=nx.Price.close.latest.rank()) == korea
    assert nx.universe("US+KR") == nx.universe("KR+US") != nx.universe("KR")
    ranked = nx.Price.close.latest.rank(ascending=False, mask=nx.universe("KR"))
    table = nx.run_pipeline(nx.Pipeline({"rank": ranked}), start=LATE, end=LATE,
                            snapshot=tiny).table.to_pylist()  # fmt: skip
    ranks = {row["instrument_id"]: row["rank"] for row in table if row["rank"] == row["rank"]}
    assert ranks == {f"KR:T0000{n}": float(7 - n) for n in range(1, 7)}  # no US name is ranked


def test_listed_until_the_last_session(tmp_path: Path) -> None:
    """3.6 `session <= last_session`: a delisted instrument is in the universe on its last
    price session and out on the next one, the day it is delisted on, where its cell still
    is (false, not unknown); after that it has no cell. `small` delists a session later."""
    path = make_snapshot(tmp_path / "small", preset="small", markets=("KR",), n_kr=40,
                         start=dt.date(2019, 1, 2), end=dt.date(2019, 12, 31))  # fmt: skip
    gone = [r for r in pq.read_table(path / "instruments").to_pylist() if r["last_session"]]
    assert len(gone) >= 3
    found = nx.run_pipeline(nx.Pipeline({"in": nx.universe("KR")}), start="2019-01-02",
                            end="2019-12-30", snapshot=nx.open(path)).table  # fmt: skip
    cells = {(r["instrument_id"], r["session_date"]): r["in"] for r in found.to_pylist()}
    for row in gone:
        name, last, off = row["instrument_id"], row["last_session"], row["delisted_on"]
        assert last < off
        mine = {day: value for (i, day), value in cells.items() if i == name}
        assert mine[last] is True
        after = [value for day, value in mine.items() if day > last]
        assert set(after) == {False}  # one session, or two before a liquidating payment
        assert max(mine) == off  # no cell after the day it is delisted on (INV-12)


def test_unknown_market_E16(  # noqa: N802
    tiny: Snapshot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.6: a market name the snapshot does not have is E16, with the markets it has; also
    one of several. What T2.4 brings is refused by name until then, `[universe]` included."""
    wrong = {"JP": "'JP'", "KR+JP": "'JP'", "JP+CN+KR": "'CN', 'JP'", "KR+": "''"}
    for spec, unknown in wrong.items():
        graph = nx.universe("KR+US") & nx.universe(spec)  # the error is of the wrong one alone
        with pytest.raises(nx.ConfigError) as raised:
            nx.run_pipeline(nx.Pipeline({"in": graph}), start=LATE, end=LATE, snapshot=tiny)
        lines = str(raised.value).splitlines()
        names = "+".join(sorted(set(spec.split("+"))))
        assert lines[:3] == [
            "ConfigError [E16]", f"  layer  config — universe of {names!r}",
            f"  what   universe: unknown market {unknown}; snapshot markets: KR, US",
        ]  # fmt: skip
        assert lines[5] == "  fix    use one of: KR, US; several joined by +, or 'all'"
    with pytest.raises(NotImplementedError, match=r"\['exclude_microcap'\]"):
        nx.universe("KR", exclude_microcap=True)
    with pytest.raises(NotImplementedError, match="a list of instrument_id"):
        nx.universe(["KR:T00001"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "nexusbt.toml").write_text(
        '[universe]\nexclude = ["spac"]\nexclude_microcap = true\n', encoding="utf-8"
    )
    told = r"a universe does not take \['\[universe\] exclude', '\[universe\] exclude_microcap'\]"
    with pytest.raises(NotImplementedError, match=told):
        nx.universe("KR")
    with pytest.raises(NotImplementedError, match=told):  # the screen's default universe too
        nx.screen(nx.Price.close.latest, top=1, save=False, snapshot=tiny)
