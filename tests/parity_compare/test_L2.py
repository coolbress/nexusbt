"""Spec 8.1's L2 comparison, the engine side: it reads what `parity.run` left in
`.scratch/parity/small` and never imports zipline (2.5, R-64).

The comparison universe of L2-a and L2-c leaves out, whole, an instrument with a cash
dividend whose amount is published after its ex-date, or amended or cancelled after the
amount was booked (the L2-c row; the owner, 2026-11-28, #901). `parity.universe` finds them
with pandas; this side finds them again with the engine's resolver (5.3.3a).
"""

from __future__ import annotations

import datetime as dt
import functools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pytest

from nexusbt_tds.actions import Resolution, ResolvedActions, resolve

pytestmark = pytest.mark.parity

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".scratch" / "parity" / "small"
RUN = "uv run --project tests/parity python -m parity.run --suite all --fixture small"
#: `parity.universe.REASONS`, which this side cannot import (2.5); the test compares them
REASONS = ("dividend_amount_after_ex_date", "dividend_changed_after_booked")
#: Measured on `small` by a script on 2026-11-28 (#901): instruments left out, by reason. A
#: change to the synthetic generator that moves them is a change to this comparison's scope.
LEFT_OUT = {"KR": {REASONS[0]: 34, REASONS[1]: 0}, "US": {REASONS[0]: 0, REASONS[1]: 1}}


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    path = OUT / "manifest.json"
    if not path.exists():
        pytest.fail(f"{path} is missing: run `{RUN}` first (spec 8.1)")
    found: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return found


def _booked(
    at: ResolvedActions, chain: str, then: Callable[[dt.datetime], ResolvedActions]
) -> tuple[Resolution, dt.datetime] | None:
    """The version an amount is booked from, and when: at the ex-date when its terms are out,
    else when they are (5.3.3a (4)); None when none is ever booked."""
    r = at.chains.get(chain)
    while r is not None and r.terms_pending:
        if r.ts_terms is None:  # an amount never published
            return None
        moment = r.ts_terms
        r = then(moment).chains.get(chain)
        if r is not None and not r.terms_pending:
            return (r, moment) if r.effective else None
    return None if r is None or not r.effective or r.ts_effective is None else (r, r.ts_effective)


def resolver_left_out(snapshot: Path, market: str) -> dict[str, list[str]]:
    """The resolver's answer to `parity.universe.left_out`: each instrument under the first
    reason of `REASONS` it meets."""
    table = ds.dataset(snapshot / "corporate_actions").to_table()
    mine = pc.starts_with(table["instrument_id"], f"{market}:")
    table = table.filter(pc.and_(mine, pc.equal(table["affects"], "total_only")))
    then = functools.lru_cache(maxsize=None)(lambda c: resolve(table, c))
    final = resolve(table, None)
    rows = table.to_pandas()
    stamps = rows.melt("instrument_id", ["ts_announced", "ts_terms_available", "ts_effective"])
    moments = stamps.dropna().groupby("instrument_id")["value"].unique()  # where a version turns
    met: dict[str, set[str]] = {}
    for chain, last in final.chains.items():
        if last.ts_effective is None:
            continue
        at = then(last.ts_effective)
        r = at.chains.get(chain)
        if r is not None and r.terms_pending and r.status != "cancelled":  # it waits for none
            met.setdefault(last.instrument_id, set()).add(REASONS[0])
            continue
        booked = _booked(at, chain, then)
        if booked is None:
            continue
        version, moment = booked
        for c in sorted(t.to_pydatetime() for t in moments[last.instrument_id]):
            r = then(c).chains.get(chain) if c > moment else None
            if r is None or r.event_id == version.event_id:
                continue
            if (
                r.status == "cancelled"
                or r.effects.cash_per_share != version.effects.cash_per_share
            ):
                met.setdefault(last.instrument_id, set()).add(REASONS[1])  # 5.3.3a (7)
                break
    found: dict[str, list[str]] = {reason: [] for reason in REASONS}
    for instrument in sorted(met):
        found[next(r for r in REASONS if r in met[instrument])].append(instrument)
    return found


def test_L2_universe_matches_the_resolver(manifest: dict[str, Any]) -> None:  # noqa: N802
    """The zipline side's left-out instruments are the engine resolver's, reason by reason,
    and as many as #901 measured on `small`."""
    snapshot = Path(manifest["snapshot"])
    for market, found in manifest["markets"].items():
        theirs = found["left_out"]
        assert theirs == resolver_left_out(snapshot, market), market
        assert {k: len(v) for k, v in theirs.items()} == LEFT_OUT[market], market


def test_bundle_closes_a_delisted_holding_on_its_exit_date(manifest: dict[str, Any]) -> None:
    """zipline reads each delisted instrument's `auto_close_date` as the package's
    `exit_date` (TDS 9.1's table), and none for the others: its default would keep a
    delisted holding at its last price for good."""
    exits = ds.dataset(Path(manifest["snapshot"]) / "delistings").to_table().to_pandas()
    exits = exits.set_index("instrument_id")["exit_date"].map(pd.Timestamp)
    for market in manifest["markets"]:
        theirs = pd.read_parquet(OUT / f"assets-{market}.parquet").set_index("instrument_id")
        closes = theirs["auto_close_date"].dt.tz_localize(None)
        mine = exits[exits.index.str.startswith(f"{market}:")]
        assert closes.notna().sum() == len(mine) > 0, market
        assert (closes[mine.index] == mine).all(), market


#: Counted on `small` when the rule was decided (#924 Decisions, 4): all `return_of_capital`
AFTER_LAST_BAR = {"KR": 5, "US": 8}


def test_bundle_leaves_out_a_distribution_after_the_last_bar(manifest: dict[str, Any]) -> None:
    """A cash event that goes ex after its instrument's last priced bar is not in zipline's
    bundle: its close at the last price already holds the amount, and paying it too would count
    it twice (8.1's conversion point; #924 Decisions, 4; G-55). Found here from the package,
    and checked against what the bundle's own dividend table holds."""
    snapshot = Path(manifest["snapshot"])
    bars = ds.dataset(snapshot / "bars", partitioning="hive").to_table(
        columns=["instrument_id", "session_date", "close"]).to_pandas()  # fmt: skip
    bars = bars[bars["close"].notna()].astype({"instrument_id": str})
    last = bars.groupby("instrument_id")["session_date"].max().map(pd.Timestamp)
    ca = ds.dataset(snapshot / "corporate_actions").to_table().to_pandas()
    ca = ca.assign(root=ca["revision_of"].fillna(ca["event_id"]))
    final = ca.sort_values("ts_announced").groupby("root").tail(1)
    cash = final[(final["status"] == "effective") & final["price_factor"].notna()
                 & (final["affects"] == "total_only")]  # fmt: skip
    ex = pd.to_datetime(cash["ex_date"])
    late = cash[ex > cash["instrument_id"].map(last)]
    for market, found in manifest["markets"].items():
        mine = late[late["instrument_id"].str.startswith(f"{market}:")]
        assert found["cash_after_last_bar"] == sorted(mine["event_id"]), market
        assert len(mine) == AFTER_LAST_BAR[market], market
        paid = pd.read_parquet(OUT / f"dividends-{market}.parquet")
        assert len(paid) > 0, market
        assert (paid["ex_date"] <= paid["instrument_id"].map(last)).all(), market


def test_bundle_pays_each_cash_event_on_its_ex_date(manifest: dict[str, Any]) -> None:
    """zipline is given each cash event's ex-date as its pay date (8.1's conversion point; #924
    Decisions, 7): it then earns and pays in one step, so its `portfolio_value`, which leaves
    out what it is owed, holds the amount from the ex-date as the engine's value does, and no
    pay date falls on no session, where zipline would never pay. Read from its own table."""
    for market in manifest["markets"]:
        paid = pd.read_parquet(OUT / f"dividends-{market}.parquet")
        assert len(paid) > 0, market
        assert (paid["pay_date"] == paid["ex_date"]).all(), market


def test_resolver_left_out_reads_one_case_of_each_reason(tmp_path: Path) -> None:
    """A hand-made table: a dividend whose amount comes after its ex-date, one amended after it
    was paid, one amended before its ex-date, and one cancelled before its ex-date whose
    cancelling row's `ts_terms_available` is after it (as `small`'s KR:T00101's is), and an
    instrument meeting both reasons, filed under the first, and an amendment after payment
    that a later one reverses (two corrections, 5.3.3a (7))."""
    ex = dt.datetime(2020, 3, 2, tzinfo=dt.UTC)
    day = dt.timedelta(days=1)
    rows = [  # (event, instrument, revision_of, status, cash, announced, terms)
        ("a", "KR:A", None, "effective", 1.0, ex - 9 * day, ex + 30 * day),
        ("b", "KR:B", None, "effective", 2.22, ex - 9 * day, None),
        ("b2", "KR:B", "b", "effective", 2.77, ex + 40 * day, None),
        ("c", "KR:C", None, "effective", 1.0, ex - 9 * day, None),
        ("c2", "KR:C", "c", "effective", 1.5, ex - 2 * day, None),
        ("d", "KR:D", None, "announced", 1.0, ex - 9 * day, None),
        ("d2", "KR:D", "d", "cancelled", 1.0, ex - 2 * day, ex + 30 * day),
        ("e", "KR:E", None, "effective", 1.0, ex - 9 * day, None),  # both reasons: the first
        ("e2", "KR:E", "e", "effective", 1.2, ex + 40 * day, None),
        ("f", "KR:E", None, "effective", 1.0, ex - 9 * day, ex + 30 * day),
        ("g", "KR:G", None, "effective", 2.22, ex - 9 * day, None),  # amended, then back
        ("g2", "KR:G", "g", "effective", 2.77, ex + 10 * day, None),
        ("g3", "KR:G", "g2", "effective", 2.22, ex + 20 * day, None),
    ]
    names = ["event_id", "instrument_id", "revision_of", "status", "cash_per_share",
             "ts_announced", "ts_terms_available"]  # fmt: skip
    columns: dict[str, list[Any]] = {n: [r[k] for r in rows] for k, n in enumerate(names)}
    stamp = pa.timestamp("us", tz="UTC")
    table = pa.table(columns | {
        "ts_announced": pa.array(columns["ts_announced"], stamp),
        "ts_terms_available": pa.array(columns["ts_terms_available"], stamp),
        "ts_effective": pa.array([ex] * len(rows), stamp), "kind": ["cash_dividend"] * len(rows),
        "affects": ["total_only"] * len(rows),
    })  # fmt: skip
    (tmp_path / "corporate_actions").mkdir()
    ds.write_dataset(table, tmp_path / "corporate_actions", format="parquet")
    expected = {REASONS[0]: ["KR:A", "KR:E"], REASONS[1]: ["KR:B", "KR:G"]}
    assert resolver_left_out(tmp_path, "KR") == expected
