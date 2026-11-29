"""Print the terminal value of one held delisting under each `[delisting] policy`.

Run it: `uv run python examples/dev/show_terminal_value.py`. It writes the synthetic `small`
package (spec 4.8) of KR for 2019 to a temporary folder, takes its first delisting of each
`exit_value_status`, and shows T2.7a's "Done means" for 100 shares held into it: the amount,
the instant it is known and its basis (spec 5.6.13), from the one function `terminal_value`.

The holding's path is the plain one: no split and no distribution between the reference date
and the terminal session, so `ref_units = ref* = ref_price`. The amount is asked for at the
end of 2019: an observed amount made public after that prints as not known yet.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

import nexusbt as nx
from nexusbt.contracts import (
    DelistingPolicy,
    HeldPath,
    TerminalRule,
    UnknownInclusionPolicy,
    terminal_value,
)
from nexusbt.testing.synth import make_snapshot

SHARES = 100
AS_OF = dt.datetime(2019, 12, 31, tzinfo=dt.UTC)


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = make_snapshot(Path(folder) / "snapshot", preset="small", markets=("KR",), n_kr=120,
                             start=dt.date(2019, 1, 2), end=dt.date(2019, 12, 31))  # fmt: skip
        calendar = nx.open(path).calendar("KR")
        rows = pq.read_table(path / "delistings").sort_by("exit_date").to_pylist()
        for status in ("observed", "estimated", "unobserved"):
            row = next(r for r in rows if r["exit_value_status"] == status)
            # the terminal session x: the first session on or after `exit_date`
            x = int(np.searchsorted(calendar.dates, np.datetime64(row["exit_date"])))
            opens = calendar.ts_open[x].item().replace(tzinfo=dt.UTC)
            print(f"{row['instrument_id']}  {status}  exit {row['exit_date']}  "
                  f"ref_price {row['ref_price']:g}  ret_observed {row['ret_observed']}  "
                  f"ret_policy {row['ret_policy']}  ret_lo {row['ret_lo']}  "
                  f"ret_hi {row['ret_hi']}")  # fmt: skip
            for policy in DelistingPolicy:
                rule = TerminalRule(policy, UnknownInclusionPolicy.CONSERVATIVE)
                amount, known, basis = terminal_value(SHARES, HeldPath(opens), row, rule, AS_OF)
                shown = "not known yet" if amount is None else f"{amount:.2f}"
                print(f"  {policy.value:<21}amount {shown:>13}  "
                      f"ts_known {known:%Y-%m-%dT%H:%M:%SZ}  basis {basis or '-'}")  # fmt: skip
            print()


if __name__ == "__main__":
    main()
