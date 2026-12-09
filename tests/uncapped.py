"""A synthetic package whose volume no test order comes near, and with `UNCAPPED`'s keys one ADV
session enough: whole runs whose tests read other than the volume cap (5.6.6)."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt_tds.hash import write_hashes

#: The `[execution]` keys such a run is given: one ADV session is enough.
UNCAPPED = {"adv_min_obs": 1}


def uncapped(root: Path) -> None:
    """`root`'s bars with their volume times 10^9, the package's hashes written again, in
    place: the caller keeps the path the generator gave, which the public-hygiene check
    traces to its synthetic source (2.7)."""
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in (d for d in data["datasets"] if d["name"] == "bars_1d"):
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            at = table.schema.get_field_index("volume")
            scaled = pc.multiply(table["volume"], pa.scalar(1e9))
            table = table.set_column(at, "volume", scaled.cast(table.schema.field(at).type))
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
