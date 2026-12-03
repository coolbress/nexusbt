"""The saved runs of `nx.screen` and `nx.run_pipeline(save=True)` mask the package's own words
in their manifest as the backtest's run does (spec 5.9.2, 5.9.3; #919 Decision 33, #1003): a
calendar's `source` is the producer's free text (TDS 5.4), and `manifest.json` is a file a
person may hand on."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.data import Snapshot
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes

pytestmark = pytest.mark.unit

#: Two paths of someone's machine and one description with no path's shape.
SAID = ("/home/someone/cal.csv", "C:\\Users\\someone\\cal.parquet", "exchange calendar")


@pytest.fixture(scope="module")
def tiny(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`tiny` whose calendar rows name, in turn, each of `SAID` as their `source`."""
    root = make_snapshot(tmp_path_factory.mktemp("tiny") / "pkg", preset="tiny")
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for f in next(d["files"] for d in data["datasets"] if d["name"] == "calendar_sessions"):
        table = pq.read_table(part := root / f["path"])
        at = table.schema.get_field_index("source")
        said = pa.array([SAID[i % 3] for i in range(table.num_rows)], table.schema.field(at).type)
        pq.write_table(table.set_column(at, "source", said), part)
        f.update(bytes=part.stat().st_size)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project whose `m.py` is the entry file, pinning in the index only."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "nexusbt.toml").write_text('[data]\npins = "index"\n', encoding="utf-8")
    (tmp_path / "m.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(tmp_path / "m.py"), raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def said_in_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """The open's record with a dataset of someone's path among `data.unchecked` and a
    fallback sentence naming it, as a producer's names would bring them (4.4-5)."""
    recorded = Snapshot._recorded

    def with_paths(self: Snapshot) -> dict[str, Any]:
        found = recorded(self)
        found["data"]["unchecked"].append(SAID[0])
        found["assumptions"].append(f"fallback read from {SAID[1]}")
        return found

    monkeypatch.setattr(Snapshot, "_recorded", with_paths)


def _manifest(project: Path, run_id: str | None) -> str:
    assert run_id is not None
    return (project / "runs" / run_id / "manifest.json").read_text(encoding="utf-8")


def _shown(text: str) -> None:
    """Each market's sources masked, once each, distinct and sorted; `data` and `assumptions`
    masked too; no path left in the file."""
    manifest = json.loads(text)
    assert {m: v["calendar_sources"] for m, v in manifest["markets"].items()} == {
        m: ["<local path>", "exchange calendar"] for m in ("KR", "US")
    }
    assert manifest["data"]["unchecked"][-1] == "<local path>"
    assert manifest["assumptions"][-1] == "<local path>"
    assert "someone" not in text


def test_a_screen_masks_the_packages_own_words(tiny: Path, project: Path) -> None:
    found = nx.screen(nx.Price.close.latest, top=2, snapshot=str(tiny))
    _shown(_manifest(project, found.run_id))


def test_a_calendar_source_naming_this_machine_is_masked_whatever_its_shape(
    tiny: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1003 Decisions 2 to 4: on a machine whose host is `exchange.example`, the source
    `exchange calendar` names it, with no path's shape, and is masked as a path is."""
    monkeypatch.setattr(socket, "gethostname", lambda: "exchange.example")
    found = nx.screen(nx.Price.close.latest, top=2, snapshot=str(tiny))
    text = _manifest(project, found.run_id)
    markets = json.loads(text)["markets"]
    assert {m: v["calendar_sources"] for m, v in markets.items()} == {
        m: ["<local path>"] for m in ("KR", "US")
    }
    assert "exchange calendar" not in text


def test_a_saved_pipeline_masks_the_packages_own_words(tiny: Path, project: Path) -> None:
    pipe = nx.Pipeline({"close": nx.Price.close.latest})
    got = nx.run_pipeline(pipe, start="2020-01-06", end="2020-01-08", snapshot=str(tiny),
                          save=True)  # fmt: skip
    _shown(_manifest(project, got.run_id))
