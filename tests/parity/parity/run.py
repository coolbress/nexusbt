"""`python -m parity.run --suite all --fixture small` (spec 8.1, 9.1).

Writes the CI fixture, synthetic `small` with prices to 3 decimals (4.8 (5a)), through the
engine's own environment; ingests a zipline bundle per market; and leaves for
`tests/parity_compare` the bars zipline reads back (`readback-<market>.parquet`), each asset's
`auto_close_date` as zipline reads it (`assets-<market>.parquet`), the cash events its bundle
holds (`dividends-<market>.parquet`), L2-a's, L2-b's and L2-c's NAV and fills on `small`
with 2 decimals (`run_l2`) and
`manifest.json`, with the instruments each market's L2 comparison leaves out
(`parity.universe`), under `.scratch/parity/<fixture>/`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from importlib.metadata import version
from itertools import product
from pathlib import Path

import pandas as pd
from zipline.data import bundles

from parity import l1, l2, universe
from parity.bundle import BUNDLES, CALENDARS, make_bundle, reader

ROOT = Path(__file__).resolve().parents[3]  # the repository


def tool(name: str, *args: str) -> str:
    """Run `name` from PATH with `args` in the repository, outside this environment; its
    output."""
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} is not on PATH")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    done = subprocess.run([found, *args], cwd=ROOT, env=env, check=True,  # noqa: S603 - a tool from PATH, this repository's paths
                          capture_output=True, text=True)  # fmt: skip
    return done.stdout


def fixture(out: Path, decimals: int = 3, folder: str = "snapshot") -> Path:
    """`small` with `price_decimals=decimals` (4.8 (5a)), made by the engine's generator in
    the engine's environment: this one never imports nexusbt."""
    snapshot = out / folder
    tool("uv", "run", "--project", str(ROOT), "python", "-m", "nexusbt.testing.synth", "--preset",
         "small", "--price-decimals", str(decimals), "--out", str(snapshot))  # fmt: skip
    return snapshot


def run_l2(out: Path) -> dict[str, object]:
    """L2-a, L2-b and L2-c on `small` with 2 decimals (#924 Decisions, 8) over the comparison
    universe: each market's daily NAV and cash, fills, holdings, fractions of a share settled
    and orders the volume limit carried over (`L2<a|b|c>-<market>-nav`, `-fills`, `-held`,
    `-fractions`, `-capped.parquet`), the preset's costs L2-b ran with, and the values
    the engine side checks its own package against: no path, as it makes the package itself
    (#924 Decisions, 9)."""
    snapshot = fixture(out, decimals=2, folder="snapshot-l2")
    whole = json.loads((snapshot / "tds.json").read_text(encoding="utf-8"))["hashes"]
    found = {m: universe.left_out(snapshot, m) for m in CALENDARS}
    drop = {i for reasons in found.values() for ids in reasons.values() for i in ids}
    package = l2.subset(snapshot, out / "l2", drop, tool)
    for (case, top_n), market in product(l2.TOP.items(), CALENDARS):
        found_case = l2.run_l2a(make_bundle(package, market), market, top_n,  # a fresh bundle
                                case in l2.COSTS)  # fmt: skip
        kinds = ("nav", "fills", "held", "fractions", "capped")
        for kind, table in zip(kinds, found_case, strict=True):
            table.to_parquet(out / f"L2{case}-{market}-{kind}.parquet", index=False)
    hashes = json.loads((package / "tds.json").read_text(encoding="utf-8"))["hashes"]
    return {"fixture_semantic_hash": whole["semantic_sha256"],
            "compared_semantic_hash": hashes["semantic_sha256"],
            "price_decimals": 2, "start": l2.START, "top_n": l2.TOP,
            "window": l2.WINDOW, "capital": l2.CAPITAL, "left_out": found,
            "costs": {"cases": sorted(l2.COSTS), "slippage_bps": l2.SLIPPAGE_BPS,
                      "volume_limit": l2.VOLUME_LIMIT, "per_share": l2.PER_SHARE}}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m parity.run")
    parser.add_argument("--suite", choices=["L1", "all"], default="all")
    parser.add_argument("--fixture", choices=["small"], default="small")
    parser.add_argument("--out", type=Path, default=ROOT / ".scratch" / "parity")
    args = parser.parse_args(argv)
    began, out = time.perf_counter(), args.out / args.fixture
    started = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    snapshot = fixture(out)
    os.environ["ZIPLINE_ROOT"] = str(out / "zipline")
    markets = {}
    for market in CALENDARS:
        name = make_bundle(snapshot, market)
        bars = reader(name)
        sids = {sid: iid for iid, sid in BUNDLES[name].sids.items()}
        long = pd.concat({c: f.stack() for c, f in bars.frames.items()}, axis=1)
        long.index.names = ["session_date", "sid"]
        long = long.reset_index().dropna(subset=["close"])
        long.insert(0, "instrument_id", long.pop("sid").map(sids))
        long.to_parquet(out / f"readback-{market}.parquet", index=False)
        assets = bundles.load(name).asset_finder.retrieve_all(sorted(sids))
        pd.DataFrame({"instrument_id": [sids[a.sid] for a in assets],
                      "auto_close_date": [a.auto_close_date for a in assets]}
                     ).to_parquet(out / f"assets-{market}.parquet", index=False)  # fmt: skip
        paid = pd.read_sql("SELECT sid, ex_date, pay_date FROM dividend_payouts",
                           bundles.load(name).adjustment_reader.conn)  # fmt: skip
        paid.insert(0, "instrument_id", paid.pop("sid").map(sids))
        paid.assign(**{d: pd.to_datetime(paid[d], unit="s") for d in ("ex_date", "pay_date")}
                    ).to_parquet(out / f"dividends-{market}.parquet", index=False)  # fmt: skip
        markets[market] = {"bundle": name, "scaled": BUNDLES[name].scales,
                           "left_out": universe.left_out(snapshot, market),
                           "cash_after_last_bar": list(BUNDLES[name].after_last_bar)}  # fmt: skip
        split = make_bundle(snapshot, market, dividends=False)
        total = l1.run(name, l1.total_cases(market), market)
        found = total.merge(l1.run(split, l1.split_cases(market), market),
                            on=["session_date", "instrument_id"])  # fmt: skip
        found.to_parquet(out / f"L1-{market}.parquet", index=False)
        print(f"{market}: {len(sids)} instruments, {len(BUNDLES[name].scales)} scaled")
    found_l2 = run_l2(out) if args.suite == "all" else None
    hashes = json.loads((snapshot / "tds.json").read_text(encoding="utf-8"))["hashes"]
    manifest = {
        "suite": args.suite, "fixture": args.fixture, "snapshot": str(snapshot), "started": started,
        "commit": tool("git", "rev-parse", "--short", "HEAD").strip(),
        "fixture_semantic_hash": hashes["semantic_sha256"],
        "zipline_version": version("zipline-reloaded"), "markets": markets, "l2": found_l2,
        "environment": {"python": platform.python_version(), "platform": sys.platform,
                        "pandas": version("pandas"), "numpy": version("numpy")},
        "seconds": round(time.perf_counter() - began, 1),
    }  # fmt: skip
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"parity.run {args.suite} {args.fixture}: {manifest['seconds']} s, {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
