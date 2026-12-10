"""`table_value_hash` (spec 5.9.2 `outputs{file: {physical_sha256, value_sha256}}`, 5.9.4): a
run output table's value hash is TDS 4.5's canonical serialisation, each column's type tag read
from its Arrow type (#250 Decisions, 2026-11-20)."""

from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
import tracemalloc
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

import nexusbt_tds.hash as hash_module
from nexusbt.data import table_value_hash
from nexusbt_tds.hash import encode_table

pytestmark = pytest.mark.unit

_PEAK_BOUND = 2_000_000  # bytes

_UTC = pa.timestamp("us", tz="UTC")


def _table() -> pa.Table:
    return pa.table({
        "market": pa.array(["KR", "KR", "US"], pa.string()),
        "session_date": pa.array([dt.date(2020, 1, 7), dt.date(2020, 1, 6), dt.date(2020, 1, 6)]),
        "decision_ts": pa.array([1, 2, 3], _UTC),
        "n": pa.array([1, None, 3], pa.int64()),
        "code": pa.array([0, 1, 2], pa.int32()),
        "keep": pa.array([True, False, None]),
        "x": pa.array([0.5, float("nan"), -0.0]),
    })  # fmt: skip


def test_the_hash_is_tds_4_5_with_the_tags_of_the_arrow_types() -> None:
    table = _table()
    tags = [("market", "string"), ("session_date", "date"), ("decision_ts", "ts_us"),
            ("n", "i64"), ("code", "i32"), ("keep", "bool"), ("x", "f64")]  # fmt: skip
    key = ("session_date", "market")
    expected = hashlib.sha256(encode_table(table, tags, key)).hexdigest()
    assert table_value_hash(table, key) == expected


def test_row_order_and_chunks_do_not_change_it() -> None:
    table = _table()
    shuffled = pa.concat_tables([table.slice(2), table.slice(0, 2)])
    assert table_value_hash(shuffled, ("session_date", "market")) == table_value_hash(
        table, ("session_date", "market")
    )


def test_a_value_change_changes_it() -> None:
    table = _table()
    changed = table.set_column(6, "x", pa.array([0.5, 1.0, 0.0]))
    assert table_value_hash(changed, ()) != table_value_hash(table, ())


def test_dictionary_and_list_columns_take_their_values_tags() -> None:
    """A dictionary column hashes as its values' type; a list as `list<T>`; a list of lists has
    no TDS type (3.2)."""
    table = pa.table({"c": pa.array(["a", "b"]).dictionary_encode(),
                      "l": pa.array([[1.0], None], pa.list_(pa.float64()))})  # fmt: skip
    tags = [("c", "string"), ("l", "list<f64>")]
    assert table_value_hash(table, ()) == hashlib.sha256(encode_table(table, tags, ())).hexdigest()
    nested = pa.table({"n": pa.array([[[1]]], pa.list_(pa.list_(pa.int64())))})
    with pytest.raises(TypeError, match="n: "):
        table_value_hash(nested, ())


def _big(rows: int) -> pa.Table:
    """Rows out of key order, with ties on the key and nulls, so the merge has work to do."""
    i = np.arange(rows)
    return pa.table({
        "k": pa.array((i * 7919) % 1009, pa.int64()),
        "s": pa.array([f"s{n % 13}" for n in i], pa.string()),
        "x": pa.array(np.where(i % 11 == 0, np.nan, i * 0.25)),
        "n": pa.array([None if n % 5 == 0 else n for n in i], pa.int32()),
    })  # fmt: skip


_BIG_TAGS = [("k", "i64"), ("s", "string"), ("x", "f64"), ("n", "i32")]


@pytest.mark.parametrize("rows", [0, 63, 64, 65, 128, 1_000])
@pytest.mark.parametrize("key", [("k",), ()])
def test_a_table_of_many_batches_hashes_to_the_bytes_of_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: tuple[str, ...], rows: int
) -> None:
    """The batches are sorted apart and merged: the hex is the one `encode_table` gives, for an
    empty table, a batch less one, one batch, and one more, an exact multiple, and many."""
    table = _big(rows)
    expected = hashlib.sha256(encode_table(table, _BIG_TAGS, key)).hexdigest()
    monkeypatch.setattr(hash_module, "BATCH_ROWS", 64)  # 16 runs, merged through a temp file
    assert table_value_hash(table, key, tmp_path) == expected


def test_a_big_table_without_a_folder_is_refused_not_spilled_to_the_system_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Like the dataset hash (`spill_folder`): no `tmp_dir`, no write to the system's temporary
    folder. A table of one batch needs none."""
    monkeypatch.setattr(hash_module, "BATCH_ROWS", 64)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "system"))  # a write there is seen
    with pytest.raises(ValueError, match=r"needs a `tmp_dir`.*never used"):
        table_value_hash(_big(65), ("k",))
    assert not (tmp_path / "system").exists()
    one = _big(64)
    assert (
        table_value_hash(one, ("k",))
        == hashlib.sha256(encode_table(one, _BIG_TAGS, ("k",))).hexdigest()
    )


def test_it_leaves_no_temporary_file_and_takes_the_folder_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(hash_module, "BATCH_ROWS", 64)
    seen: list[Path] = []
    real = hash_module.SortedRuns.add

    def watch(self: hash_module.SortedRuns, run: list[hash_module.Record]) -> None:
        real(self, run)
        seen.extend(self.spilled)

    monkeypatch.setattr(hash_module.SortedRuns, "add", watch)
    table_value_hash(_big(300), ("k",), tmp_path)
    assert seen
    assert all(p.is_relative_to(tmp_path) and not p.exists() for p in seen)
    assert list(tmp_path.iterdir()) == []


def test_the_peak_memory_is_a_batch_not_the_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """20 batches of 1,000 rows: measured, the batches peak at about 0.9 MB where the all-rows
    `encode_table` peaks at about 6.9 MB, and that one grows with the table; the bound is 2 MB."""
    monkeypatch.setattr(hash_module, "BATCH_ROWS", 1_000)
    table = _big(20_000)
    tracemalloc.start()
    try:
        table_value_hash(table, ("k",), tmp_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < _PEAK_BOUND


def test_a_type_with_no_tds_tag_is_refused() -> None:
    table = pa.table({"s": pa.array([{"a": 1}])})
    with pytest.raises(TypeError, match=r"s: .*struct"):
        table_value_hash(table, ())
