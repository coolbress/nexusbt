"""Print the size of `nx.universe("KR")` each session beside the listed count of that session.

Run it: `uv run python examples/dev/show_universe.py`. It writes the synthetic `small` package
(spec 4.8) of KR and US for 2019 to a temporary folder and shows T2.4a's "Done means":

1. per session, how many instruments `nx.universe("KR")` holds and how many KR instruments are
   listed that session, counted from the `instruments` file (spec 3.6: the same number, as a
   universe is the listed instruments), a line for each session the count changes on;
2. a market name the snapshot does not have is E16, with the markets it has.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from collections import Counter
from pathlib import Path

import pyarrow.parquet as pq

import nexusbt as nx
from nexusbt.testing.synth import make_snapshot


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = make_snapshot(Path(folder) / "snapshot", preset="small", n_kr=40, n_us=20,
                             start=dt.date(2019, 1, 2), end=dt.date(2019, 12, 31))  # fmt: skip
        snapshot = nx.open(path)

        def run(market: str) -> nx.PipelineResult:
            return nx.run_pipeline(nx.Pipeline({"in": nx.universe(market)}), start="2019-01-02",
                                   end="2019-12-30", markets=["KR"], snapshot=snapshot)  # fmt: skip

        rows = run("KR").table.to_pylist()
        inside = Counter(row["session_date"] for row in rows if row["in"])
        # the listed count is counted here from the package's `instruments` file, not by the
        # engine: `listed_on <= session <= last_session`, no `last_session` while listed
        names = [r for r in pq.read_table(path / "instruments").to_pylist()
                 if r["market"] == "KR" and r["asset_class"] == "equity"]  # fmt: skip
        listed = {day: sum(r["listed_on"] <= day <= (r["last_session"] or day) for r in names)
                  for day in sorted({row["session_date"] for row in rows})}  # fmt: skip
        print(f"{'session':<12}{'universe':>9}{'listed':>8}")
        shown = None
        for day in sorted(listed):
            if (inside[day], listed[day]) != shown:
                shown = (inside[day], listed[day])
                print(f"{day!s:<12}{inside[day]:>9}{listed[day]:>8}")
        same = all(inside[day] == listed[day] for day in listed)
        print(f"{len(listed)} sessions; universe = listed on every one: {same}")
        print()
        try:
            run("JP")
        except nx.ConfigError as error:
            print(error)


if __name__ == "__main__":
    main()
