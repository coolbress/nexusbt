"""What the manifest's `config` hides (5.9.2): the file may be handed to someone else. The
decisions named are #919's."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from nexusbt.config import DEFAULTS, SCHEMA, _load_layers, _manifest_settings
from nexusbt.config._places import PATHS, Place, record

pytestmark = pytest.mark.unit

CLI, FILE = Place.CLI, Place.FILE
LOCAL, MACHINE = "<local path>", "/home/someone/data/demo"


@pytest.fixture(autouse=True)
def _no_data_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)


def toml(at: Path, text: str) -> Path:
    (path := at / "nexusbt.toml").write_text(text, encoding="utf-8")
    return path


def shown(path: Path | None = None, *layers: Mapping[str, Any]) -> dict[str, Any]:
    config = _load_layers(path, run=[(CLI, x) for x in layers], markets={"KR": "KRW"})
    return _manifest_settings(config)


def value(key: str, layer: Mapping[str, Any]) -> Any:
    return shown(None, layer)["config"][key]["value"]


def test_the_seven_path_keys_show_only_a_default_or_empty_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 11."""
    found = shown(toml(tmp_path, f'[data]\npath = "{MACHINE}"\n[runs]\ndir = "runs"\n'))["config"]
    assert found["data.path"] == {"value": LOCAL, "place": "nexusbt.toml"}
    assert found["runs.dir"] == {"value": "runs", "place": "nexusbt.toml"}
    assert found["live.book_dir"]["value"] == "runs/books"  # its default, slash and all
    assert (found["data.root"]["value"], found["costs.table"]["value"]) == (None, "default")
    assert found["project.name"] == {"value": "<folder name>", "place": "default"}
    assert shown(None, {"project": {"name": "mine"}})["config"]["project.name"]["value"] == "mine"
    assert value("runs.dir", {"runs": {"dir": ""}}) == ""  # an empty value is kept
    # written out, so a key dropped from PATHS fails here; without a path's shape, since a
    # folder's name can be a person's. `data.root` has to be a folder that is there
    seven = ("data.root", "data.path", "runs.dir", "live.book_dir", "live.orders_dir",
             "costs.table", "costs.provisional_table")  # fmt: skip
    assert set(seven) == PATHS
    (tmp_path / "someone").mkdir()
    (tmp_path / "someone" / "LATEST").write_text("one", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for key in seven:
        table, name = key.split(".")
        assert value(key, {table: {name: "someone"}}) == LOCAL, key
    # nothing else is hidden when nothing is given
    hidden = [k for k, v in shown()["config"].items() if str(v["value"]).startswith("<")]
    packs = [k for k, v in shown()["config"].items() if v["value"] == "<rules pack>"]
    assert set(hidden) == {"project.name", *packs}


def test_a_data_root_from_the_environment_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (snapshot := tmp_path / "root" / "one").mkdir(parents=True)
    (snapshot / "tds.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("NEXUSBT_DATA_ROOT", str(tmp_path / "root"))
    found = shown()
    assert found["config"]["data.root"] == {"value": LOCAL, "place": "default"}
    assert str(tmp_path) not in json.dumps(found)


def test_a_string_of_a_paths_shape_is_masked_under_any_key() -> None:
    """Decisions 13 and 15."""
    for series in ("someone_series.csv", "SOMEONE.PARQUET", "BRK/B", "..\\someone", "~someone"):
        assert value("benchmarks.KR", {"benchmarks": {"KR": series}}) == LOCAL, series
    assert value("benchmarks.KR", {"benchmarks": {"KR": "KR:T00001"}}) == "KR:T00001"
    assert value("data.snapshot", {"data": {"snapshot": MACHINE}}) == LOCAL
    assert value("data.snapshot", {"data": {"snapshot": "20261027-143144"}}) == "20261027-143144"
    # Decision 15's example, and in a list or a table only the strings that match
    skip = "/home/someone/skip.csv"
    assert value("universe.exclude", {"universe": {"exclude": [skip]}}) == [LOCAL]
    two = {"universe": {"exclude": ["etf", skip]}}
    assert value("universe.exclude", two) == ["etf", LOCAL]
    rates = {"account": {"cash_rate": {"KRW": skip, "USD": "DFF"}}}
    assert value("account.cash_rate", rates) == {"KRW": LOCAL, "USD": "DFF"}
    # a table's own name: the whole value, since two names masked alike would be one entry
    groups = {"taxes": {"groups": {MACHINE: {"markets": ["KR"]}, "mine": {}}}}
    assert value("taxes.groups", groups) == LOCAL
    component = {"rounding": {"KR": {skip: {"mode": "down", "unit": 1}}}}
    assert value("rounding.KR", component) == LOCAL


def test_overrides_are_masked_and_compared_before_masking(tmp_path: Path) -> None:
    path = toml(tmp_path, '[runs]\ndir = "/home/someone/a"\n[universe]\nexclude = ["a/x"]\n')
    other = {"runs": {"dir": "/home/someone/b"}, "universe": {"exclude": ["b/x"]}}
    assert shown(path, other)["config_overrides"] == [
        {"key": key, "value": masked, "place": "CLI",
         "replaced": [{"value": masked, "place": "nexusbt.toml"}]}
        for key, masked in (("universe.exclude", [LOCAL]), ("runs.dir", LOCAL))
    ]  # fmt: skip
    same = {"runs": {"dir": "/home/someone/a"}, "universe": {"exclude": ["a/x"]}}
    assert shown(path, same)["config_overrides"] == []


def test_no_key_of_the_schema_lets_a_path_through() -> None:
    """Every key of the schema, a key added later too, in each of the shapes below that its
    check takes: a key whose check takes only another shape is not covered."""
    taken = set()
    for path in ("/home/someone/x", "someone.csv"):
        shapes: list[Any] = [path, [path], [path, path], {"KR": path}, {"KRW": path},
                             {"KRWUSD": path}, {path: "KR"}, {path: {}},
                             {path: ["start", "latest"]}]  # fmt: skip
        for table, keys in SCHEMA.items():
            for name, (_, check) in keys.items():
                name = "KR" if name == "*" else name
                for given in shapes:
                    found = None
                    with contextlib.suppress(Exception):  # refused: it cannot reach the file
                        found = check(given, ("KR",))
                    if found is None:
                        continue
                    key = f"{table}.{name}"
                    taken.add(key)
                    places = {key: ((FILE, found),)}
                    written = record({table: {name: found}}, places, DEFAULTS, ("KR",))
                    assert "someone" not in json.dumps(written), (key, given)
    assert len(taken) >= 18  # what takes such a string today: the check checks something
