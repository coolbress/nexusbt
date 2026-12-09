"""A synthetic package whose volume no test order comes near, for tests of a whole run that
read something other than the volume cap (5.6.6): with `UNCAPPED`'s `[execution]` keys, one
session before the fill is ADV enough, and the cap stays above every order."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt_tds.hash import write_hashes

#: The `[execution]` keys such a run is given: one ADV session is enough.
UNCAPPED = {"adv_min_obs": 1}
#: How many times the generator's volume the package holds.
TIMES = 10**9


def uncapped(root: Path) -> Path:
    """`root`'s bars with their volume times `TIMES`, the package's hashes written again."""
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in data["datasets"]:
        if dataset["name"] != "bars_1d":
            continue
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            at = table.schema.get_field_index("volume")
            scaled = pc.multiply(table["volume"], pa.scalar(float(TIMES)))
            table = table.set_column(at, "volume", scaled.cast(table.schema.field(at).type))
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)
    return root
