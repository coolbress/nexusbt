"""The dividend data warnings of #1083 (T3.10): spec 4.5 F-05, 6.6 E30."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import warnings
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.api._record import run_warnings
from nexusbt.api._run import run_backtest
from nexusbt.contracts import ID_COLUMN, FallbacksPolicy, SnapshotError
from nexusbt.data import (
    DataConfig,
    estimated_pay_dates,
    open_snapshot,
    paid_before_ex_warned,
    paid_dates_moved,
    pay_before_ex_lines,
    unvalued_warned,
)
from nexusbt.data._capabilities import CapabilityRequest
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes

ID = ID_COLUMN
#: F-05's E30 for the one KR dividend of the package below (spec 4.5).
SAID = "dividend ex_date may equal record date for 1 KR events; entitlement may be one session late"


@pytest.fixture(scope="module")
def as_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Four KR names over 2019's first quarter, written by `kr_ex_is_record`: one cash
    dividend (KR:T00001, ex 2019-02-19) in two versions, its `record_date` its `ex_date`."""
    return make_snapshot(
        tmp_path_factory.mktemp("f05") / "data", preset="small", markets=("KR",), n_kr=4,
        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29), degrade=["kr_ex_is_record"],
    )  # fmt: skip


def changed(root: Path, at: Path, *, column: str | None = None, hint: str | None = None) -> Path:
    """A copy of `root` whose corporate actions gain the empty `column`, or whose producer
    gains the `fallback:F-05` hint."""
    copy = shutil.copytree(root, at)
    data = json.loads((copy / "tds.json").read_text(encoding="utf-8"))
    if column is not None:
        entry = next(d for d in data["datasets"] if d["kind"] == "corporate_actions")
        for f in entry["files"]:
            table = pq.read_table(part := copy / f["path"])
            table = table.append_column(column, pa.nulls(table.num_rows, pa.string()))
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size)
        entry.setdefault("columns", []).append({"name": column, "type": "string"})
    if hint is not None:
        data["producer"]["hints"]["fallback:F-05"] = hint
    (copy / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(copy)
    return copy


def rows_of(package: Path, kind: str) -> list[dict[str, Any]]:
    """Every row of the package's dataset of `kind`, from the files tds.json lists."""
    data = json.loads((package / "tds.json").read_text(encoding="utf-8"))
    (entry,) = (d for d in data["datasets"] if d["kind"] == kind)
    return [r for f in entry["files"] for r in pq.read_table(package / f["path"]).to_pylist()]


def opened(root: Path, policy: FallbacksPolicy = FallbacksPolicy.WARN) -> Any:
    config = DataConfig(root, fallbacks=policy)
    return open_snapshot(config, required=CapabilityRequest(frozenset({"backtest"})))


def test_F05_counted(  # noqa: N802 - the fallback's id
    as_record: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.5 F-05: the KR cash dividends whose `ex_date` is their `record_date` are counted, a
    dividend once whatever its versions, and the count is an E30 of the run and of the
    manifest, which keeps the key and the count."""
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (tmp_path / "nexusbt.toml").write_text(family, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    strategy = nx.Strategy(
        universe=nx.universe("KR"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    given = {"defaults": {"start": "2019-01-07", "end": "2019-01-11"},
             "data": {"path": str(as_record)}}  # fmt: skip
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        done = run_backtest(strategy, given, {"n": 3})
    told = [str(w.message) for w in seen if "[E30]" in str(w.message)]
    assert sum(SAID in t for t in told) == 1  # at the open
    assert f"E30 {SAID}" in done.warnings  # a line of the run's warnings
    manifest = done.manifest
    assert manifest is not None
    lines = [w for w in done.warnings if w.startswith("E30 ")]
    assert manifest["data"]["warnings"]["E30"] == len(lines)
    assert {"id": "F-05", "dataset": "corporate_actions", "market": "KR", "count": 1,
            "column": None} in manifest["data"]["fallbacks"]  # fmt: skip
    assert "fallback F-05 used: ex_date used as it is, no repair for KR" in manifest["assumptions"]


def test_F05_not_counted_where_the_producer_says_its_method(  # noqa: N802 - the fallback's id
    as_record: Path, tmp_path: Path
) -> None:
    """4.5 F-05: a package with an `x_*_ex_date_method` column has said how it set the
    ex-date, so nothing is counted."""
    root = changed(as_record, tmp_path / "said", column="x_krx_ex_date_method")
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        assert [f.id for f in opened(root).fallbacks] == []
    assert not [w for w in seen if "[E30]" in str(w.message)]


def test_F05_carries_the_producers_hint_and_stops_under_fail(  # noqa: N802 - the fallback's id
    as_record: Path, tmp_path: Path
) -> None:
    """The `fallback:F-05` sentence of `producer.hints` is said with the E30, never kept in
    the manifest; under `[data] fallbacks = "fail"` F-05 is E14, as every fallback (4.4-3)."""
    root = changed(as_record, tmp_path / "hint", hint="ex dates are record dates before 2020")
    with pytest.warns(UserWarning, match=r"\[E30\]") as seen:
        snapshot = opened(root)
    (told,) = [str(w.message) for w in seen if SAID in str(w.message)]
    assert "producer hint (fallback:F-05): ex dates are record dates before 2020" in told
    assert "before 2020" not in json.dumps(snapshot._recorded())
    with pytest.raises(SnapshotError, match="F-05"):
        opened(root, FallbacksPolicy.FAIL)


def test_pay_dates_moved_after_payment_are_counted(as_record: Path) -> None:
    """#1083 Decision 1 (c): the changes of a paid dividend's settlement are one E30 with
    their count, a line of the run's warnings; none, no line."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # F-05's own E30
        snapshot = opened(as_record)
    said: list[str] = []
    paid_dates_moved(snapshot, 0, said)
    assert said == []
    with pytest.warns(UserWarning, match=r"\[E30\]") as seen:
        paid_dates_moved(snapshot, 2, said)
    what = ("2 pay-date changes came after the dividend's cash was paid; the cash stays where"
            " it was paid")  # fmt: skip
    assert said == [f"E30 {what}"]
    assert what in str(seen[0].message)


def test_E28_counted(as_record: Path) -> None:  # noqa: N802 - the warning's code
    """6.6 E28: the dividends that used a pay date marked `estimated` are one E28 with their
    count, a line of the run's warnings that `data.warnings` counts under E28; none, no line."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # F-05's own E30
        snapshot = opened(as_record)
    said: list[str] = []
    estimated_pay_dates(snapshot, 0, said)
    assert said == []
    with pytest.warns(UserWarning, match=r"\[E28\]") as seen:
        estimated_pay_dates(snapshot, 3, said)
    assert said == ["E28 3 dividends used an estimated pay date"]
    message = str(seen[0].message)
    assert "cash may arrive on another day" in message
    assert "check the dates marked estimated in pay_date_status" in message
    counts, lines = run_warnings({}, [*said, "E30 x"])
    assert (counts, lines) == ({"E28": 1, "E30": 1}, [*said, "E30 x"])


def test_F09_assumption(  # noqa: N802 - the fallback's id
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.5 F-09: a US package of split-adjusted dividend amounts without dates, a dividend
    injected before a split (`EventSpec`), declared pay dates (5.6.11), read at `verify =
    "full"`: its A004 rows of the market are counted, the assumption line in the manifest and
    one warning line in the run's."""
    short: dict[str, Any] = {"start": dt.date(2019, 1, 2), "n_kr": 20, "n_us": 20}
    plain = make_snapshot(tmp_path / "plain", **short)
    events = rows_of(plain, "corporate_actions")
    split = next(r for r in events if r[ID].startswith("US:") and r["kind"] == "split")
    days = sorted(r["session_date"] for r in rows_of(plain, "bars") if r[ID] == split[ID])
    injected = {"dataset": "corporate_actions", "kind": "cash_dividend", ID: split[ID],
                "ex_date": days[days.index(split["ex_date"]) - 5].isoformat(),
                "cash_per_share": 0.5}  # fmt: skip
    package = make_snapshot(tmp_path / "f09", **short, events=[injected],
                            degrade=["us_div_split_adjusted_no_dates"])  # fmt: skip
    data = json.loads((package / "tds.json").read_text(encoding="utf-8"))
    actions = next(d for d in data["datasets"] if d["kind"] == "corporate_actions")
    actions.setdefault("params", {})["pay_date_when_missing"] = {"rule": "ex_date"}
    (package / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(package)
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (tmp_path / "nexusbt.toml").write_text(family, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    strategy = nx.Strategy(
        universe=nx.universe("US"), signal=nx.Price.close.latest,
        rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")),
    )  # fmt: skip
    given = {"defaults": {"start": "2019-01-07", "end": "2019-01-11", "base_ccy": "USD"},
             "data": {"path": str(package), "verify": "full"}}  # fmt: skip
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        done = run_backtest(strategy, given, {"n": 3})
    manifest = done.manifest
    assert manifest is not None
    (record,) = [f for f in manifest["data"]["fallbacks"] if f["id"] == "F-09"]
    assert record["market"] == "US"
    assert record["count"] >= 1
    line = f"US dividend amounts unverified (A004 {record['count']})"
    assert line in manifest["assumptions"]
    said = [w for w in done.warnings if w.startswith("E30 ") and "A004" in w]
    assert said == [f"E30 {line}"]  # one line, beside the check's own TDS-A004 count line


def test_pay_before_ex_counted(as_record: Path) -> None:
    """5.6.11, G-111: the dividends paid at their ex-date's start, their pay date before it,
    are one E30 with their count; none, no line."""
    assert pay_before_ex_lines(0) == []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # F-05's own E30
        snapshot = opened(as_record)
    said: list[str] = []
    with pytest.warns(UserWarning, match=r"\[E30\]") as seen:
        paid_before_ex_warned(snapshot, 2, said)
    what = "2 dividends had a pay date before their ex-date and were paid at the ex-date's start"
    assert said == [f"E30 {what}"]
    assert what in str(seen[0].message)


def test_unvalued_holdings_counted(as_record: Path) -> None:
    """5.6.12, G-115: spun-off holdings before their first bar are one E30 whose line has the
    number of sessions (#1084 Decisions, 19); none, no line."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # F-05's own E30
        snapshot = opened(as_record)
    said: list[str] = []
    unvalued_warned(snapshot, 0, 0, said)
    assert said == []
    with pytest.warns(UserWarning, match=r"\[E30\]") as seen:
        unvalued_warned(snapshot, 1, 2, said)
    what = "1 spun-off holding was valued at 0 before its first bar, for 2 sessions"
    assert said == [f"E30 {what} (unvalued_holdings 2)"]
    assert what in str(seen[0].message)
