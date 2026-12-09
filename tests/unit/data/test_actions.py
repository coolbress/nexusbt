"""`Snapshot.actions(market, cutoff)` (spec 5.3.3a, 2.4): one market's chains as the resolver
gives them at the cutoff, on a synthetic package (2.7)."""

from __future__ import annotations

import collections
import datetime as dt
import json
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.data import DataConfig, open_snapshot
from nexusbt.factors import SMA
from nexusbt.testing.synth import make_snapshot, write_actions
from nexusbt_tds.hash import write_hashes

SPLIT = {"kind": "split", "ex_date": "2020-01-07", "ts_effective": "2020-01-07T00:00:00Z",
         "ratio_num": 2, "ratio_den": 1, "ratio_new_per_old": 2.0, "price_factor": 0.5,
         "share_factor": 2.0, "affects": "split_and_total", "factor_method": "ratio",
         "pay_date_status": "not_applicable", "status": "effective"}  # fmt: skip


def test_actions_of_one_market_at_cutoff(tmp_path: Path) -> None:
    root = make_snapshot(tmp_path, preset="tiny", markets=("KR", "US"))
    write_actions(root, [
        SPLIT | {"event_id": "KR-1", "instrument_id": "KR:T00001",
                 "ts_announced": "2019-12-20T07:00:00Z"},
        SPLIT | {"event_id": "US-1", "instrument_id": "US:T00001",
                 "ts_announced": "2019-12-20T07:00:00Z"},
    ])  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root))
    before = snapshot.actions("KR", dt.datetime(2019, 12, 1, tzinfo=dt.UTC))
    after = snapshot.actions("KR", np.datetime64("2020-01-02T00:00:00", "us"))  # UTC, as `ready`
    assert list(after.chains) == ["KR-1"]  # the US chain is another market's
    assert before.chains["KR-1"].event_id is None  # not yet known at the cutoff
    found = after.chains["KR-1"]
    assert (found.event_id, found.affects, found.effects.price_factor) == (
        "KR-1", "split_and_total", 0.5)  # fmt: skip
    assert snapshot.actions("KR", None).chains["KR-1"].event_id == "KR-1"  # +inf: the package
    with pytest.raises(TypeError, match="aware datetime"):
        snapshot.actions("KR", dt.datetime(2020, 1, 2))  # a naive time names no instant


def test_actions_of_a_package_without_corporate_actions(tmp_path: Path) -> None:
    """A package whose profiles do not require `corporate_actions` may leave it out: no chain."""
    root = make_snapshot(tmp_path, preset="tiny", markets=("KR",))
    manifest = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    manifest["profiles"] = ["tds:minimal-daily@1.0"]  # equity-daily-core requires the dataset
    manifest["datasets"] = [d for d in manifest["datasets"] if d["kind"] != "corporate_actions"]
    (root / "tds.json").write_text(json.dumps(manifest), encoding="utf-8")
    write_hashes(root)
    assert open_snapshot(DataConfig(path=root)).actions("KR", None).chains == {}


_READ_TABLE = pq.read_table  # the real one, whatever a test has put in its place


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> collections.Counter[str]:
    """`read_table` calls from now on, counted per dataset folder (`corporate_actions`, …)."""
    seen: collections.Counter[str] = collections.Counter()

    def counting(path: Any, *args: Any, **kwargs: Any) -> pa.Table:
        seen[Path(str(path)).parent.name] += 1
        return _READ_TABLE(path, *args, **kwargs)

    monkeypatch.setattr(pq, "read_table", counting)
    return seen


def test_actions_read_each_file_once_per_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#621: many cutoffs and two markets: the files of `corporate_actions` and `instruments`
    are read once for the snapshot, and each cutoff still gets its own resolution."""
    root = make_snapshot(tmp_path, preset="tiny", markets=("KR", "US"))
    write_actions(root, [SPLIT | {"event_id": "KR-1", "instrument_id": "KR:T00001",
                                  "ts_announced": "2019-12-20T07:00:00Z"}])  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root))
    seen = _count_reads(monkeypatch)
    early = dt.datetime(2019, 12, 1, tzinfo=dt.UTC)
    late = dt.datetime(2020, 1, 2, tzinfo=dt.UTC)
    for cutoff in (early, late, early, late, None):
        for market in ("KR", "US"):
            snapshot.actions(market, cutoff)
    assert snapshot.actions("KR", early).chains["KR-1"].event_id is None
    assert snapshot.actions("KR", late).chains["KR-1"].event_id == "KR-1"
    assert dict(seen) == {"corporate_actions": 1, "instruments": 1}  # one file each, read once


def test_run_pipeline_reads_actions_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#621: `run_pipeline` reads each file of the two datasets as often over 40 decision rows
    as over 20: the reads do not grow with the rows."""
    monkeypatch.chdir(tmp_path)
    pipe = nx.Pipeline({"sma": SMA(5)})  # a term on adjusted prices resolves the actions
    reads: list[collections.Counter[str]] = []
    for end in ("2020-01-31", "2020-02-28"):
        root = make_snapshot(tmp_path / end, preset="tiny", markets=("KR",))  # a package each
        seen = _count_reads(monkeypatch)
        result = nx.run_pipeline(pipe, start="2020-01-02", end=end, snapshot=str(root))
        reads.append(seen)
        rows = len(set(result.table["session_date"].to_pylist()))
    assert rows > 20  # many decision rows in the second run
    assert reads[0]["corporate_actions"] == reads[1]["corporate_actions"], reads
    assert reads[0]["instruments"] == reads[1]["instruments"], reads
