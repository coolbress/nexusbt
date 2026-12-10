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
import math
import shutil
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq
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


def _semantic_hash(root: Path) -> str:
    found: str = json.loads((root / "tds.json").read_text(encoding="utf-8"))["hashes"][
        "semantic_sha256"]  # fmt: skip
    return found


def _without(whole: Path, out: Path, drop: set[str]) -> Path:
    """A copy of the package `whole` in `out` without the rows of the instruments in `drop`,
    in every dataset that has `instrument_id`, its hashes rewritten: `parity.l2.subset`'s edit."""
    from nexusbt_tds.hash import write_hashes

    shutil.copytree(whole, out)
    manifest = json.loads((out / "tds.json").read_text(encoding="utf-8"))
    gone = pa.array(sorted(drop), pa.string())
    for entry in manifest["datasets"]:
        kept: set[str] = set()
        for file in entry["files"]:
            table = pq.read_table(out / file["path"])
            if "instrument_id" not in table.column_names:
                continue
            table = table.filter(pc.invert(pc.is_in(table["instrument_id"], gone)))
            pq.write_table(table, out / file["path"])
            kept |= set(table["instrument_id"].to_pylist())
            file.update(rows=table.num_rows, bytes=(out / file["path"]).stat().st_size)
        if kept and "instruments" in entry.get("coverage", {}):
            entry["coverage"]["instruments"] = len(kept)
    (out / "tds.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_hashes(out)
    return out


@pytest.fixture(scope="module")
def l2_whole(manifest: dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Path:
    """L2's package, made here (#924 Decisions, 9): `small` with 2 decimals, as the runner's
    command makes it; the same data as zipline's, asserted by the hash the runner recorded."""
    from nexusbt.testing.synth import make_snapshot

    whole = make_snapshot(tmp_path_factory.mktemp("l2") / "whole", preset="small",
                          price_decimals=2)  # fmt: skip
    assert _semantic_hash(whole) == manifest["l2"]["fixture_semantic_hash"]
    return whole


@pytest.fixture(scope="module")
def l2_package(manifest: dict[str, Any], l2_whole: Path) -> Path:
    """`l2_whole` without the instruments the resolver leaves out, as zipline's: the hash the
    runner recorded for its own edit, asserted."""
    drop = {i for m in manifest["markets"] for ids in resolver_left_out(l2_whole, m).values()
            for i in ids}  # fmt: skip
    compared = _without(l2_whole, l2_whole.with_name("compared"), drop)
    assert _semantic_hash(compared) == manifest["l2"]["compared_semantic_hash"]
    return compared


def test_L2_universe_leaves_out_instruments_with_dividend_terms_known_late(  # noqa: N802
    manifest: dict[str, Any], l2_whole: Path, l2_package: Path
) -> None:
    """The zipline side's left-out instruments are the engine resolver's, reason by reason,
    and as many as #901 measured on `small`: on L1's package, and on L2's (2 decimals, #924
    Decisions, 8), whose compared package holds none of them."""
    compared = l2_package
    ours = {m: resolver_left_out(l2_whole, m) for m in manifest["markets"]}
    held = set(ds.dataset(compared / "instruments").to_table(
        columns=["instrument_id"]).column(0).to_pylist())  # fmt: skip
    for market, found in manifest["markets"].items():
        assert found["left_out"] == resolver_left_out(Path(manifest["snapshot"]), market), market
        for theirs in (found["left_out"], manifest["l2"]["left_out"][market]):
            assert theirs == ours[market], market
            assert {k: len(v) for k, v in theirs.items()} == LEFT_OUT[market], market
        assert not held & {i for ids in ours[market].values() for i in ids}, market


#: L2-a's run on the engine (8.1): `Returns(window)`, top N at equal weight at each month end
CCY, MINOR = {"KR": "KRW", "US": "USD"}, {"KR": 0, "US": 2}
NAV_REL = {"a": 1e-8, "b": 1e-6}  # the L2-a and L2-b rows
VALUE_ABS = 0.01  # the L2-c row, in the currency
#: The L2 cases the engine runs with the preset's own costs (the L2-b row), as `parity.l2.COSTS`
COSTS = {"b"}


def _engine_l2a(spec: dict[str, Any], package: Path, market: str, where: Path,
                case: str = "a") -> Path:  # fmt: skip
    """The engine's L2 run of `market` (L2-a, or L2-c with every instrument) under the preset
    with slippage 0, commission 0 and no volume cap, set here alone (#924 Decisions, 1; 5.6.15).
    The cap is off with `_step.bar_cap`, the preset's cap, taking every order whole (#1171).
    L2-b runs the preset as it is: its slippage, commission and same-bar cap (5.6.15)."""
    import numpy as np

    import nexusbt as nx
    from nexusbt.execution import _step
    from nexusbt.execution._knobs import APPLIED, PER_SHARE, ZIPLINE_ONLY  # what the loop reads
    from nexusbt.pipeline.factors import Returns

    assert "capacity_basis" in APPLIED  # the preset's cap acts unless set off here

    def uncapped(qty: Any, *_: Any) -> tuple[Any, Any]:
        return qty, np.zeros(len(qty), np.int8)

    strategy = nx.Strategy(universe=nx.universe(market), signal=Returns(spec["window"]),
                           rebalance=nx.monthly(),
                           portfolio=nx.top(spec["top_n"][case]))  # fmt: skip
    with pytest.MonkeyPatch.context() as patch, warnings.catch_warnings():
        # a package `parity.run` wrote has no data root beside it to pin in (4.2)
        warnings.filterwarnings("ignore", "(?s).*root pin not written")
        if case not in COSTS:
            patch.setitem(ZIPLINE_ONLY, "slippage_bps", 0.0)
            patch.setitem(PER_SHARE, "per", 0.0)
            patch.setattr(_step, "bar_cap", uncapped)
        patch.chdir(where)  # its `runs/`, out of the repository
        run = nx.backtest(strategy, preset="zipline", scenarios=False, snapshot=str(package),
                          capital=spec["capital"][market], start=spec["start"],
                          base_ccy=CCY[market])  # fmt: skip
        assert run.path is not None
        return Path(run.path).resolve()


def _engine_fills(run: Path) -> pd.Series:
    """Signed quantities by (session, instrument): the fills, and each delisted holding's close
    at the last price (`terminal_entitlement`), which zipline writes as a transaction."""
    orders = pd.read_parquet(run / "orders.parquet")
    fills = orders[orders["event_kind"] == "fill"]
    sign = fills["side"].map({"buy": 1, "sell": -1, "sell_short": -1, "buy_to_cover": 1})
    events = pd.read_parquet(run / "account_events.parquet")
    closed = events[events["kind"] == "terminal_entitlement"]
    found = pd.concat([
        pd.DataFrame({"session_date": fills["session_date"],
                      "instrument_id": fills["instrument_id"],
                      "qty": (fills["fill_qty"] * sign).astype(int)}),
        pd.DataFrame({"session_date": closed["session_date"],
                      "instrument_id": closed["instrument_id"], "qty": closed["qty_delta"]}),
    ])  # fmt: skip
    found["session_date"] = pd.to_datetime(found["session_date"])
    return found.groupby(["session_date", "instrument_id"])["qty"].sum()


#: Where the zero-cost suites' costs came from (#924 Decisions, 1)
ZERO_COSTS = ("slippage 0, commission 0, no volume cap: set in the test code, not by the preset,"
              " which fixes 5 bp, PerShare(0.001) and 10% (#924 Decisions, 1)")  # fmt: skip
#: Where L2-b's came from: the preset's own values (5.6.15), none set in the test
PRESET_COSTS = ("slippage 5 bp, commission PerShare(0.001, min 0), same-bar volume cap 10% of"
                " the bar's volume with the rest carried over: the preset's own values (5.6.15),"
                " none set in the test code")  # fmt: skip


def write_evidence(
    manifest: dict[str, Any],
    suite: str,
    cases: list[dict[str, Any]],
    more: dict[str, Any] | None = None,
    costs: str = ZERO_COSTS,
) -> Path:
    """Spec 8.1's evidence file of an L2 suite, with the instruments its comparison universe
    leaves out, as counts by reason (the L2-c row; #901), where its costs came from (`costs`),
    and `more`."""
    l2 = manifest["l2"]
    by_market = {m: {r: len(ids) for r, ids in found.items()}
                 for m, found in l2["left_out"].items()}  # fmt: skip
    found = {
        "suite": suite, "zipline_version": manifest["zipline_version"],
        "fixture": f"{manifest['fixture']} (price_decimals 2)",
        "fixture_semantic_hash": l2["fixture_semantic_hash"],
        "note": "parity does not imply realism",
        "costs": costs,
        "left_out": {r: sum(m[r] for m in by_market.values()) for r in REASONS},
        "left_out_by_market": by_market, "cases": cases,
        "environment": manifest["environment"], **(more or {}),
    }  # fmt: skip
    day = dt.datetime.now(dt.UTC).strftime("%Y%m%d")
    path = ROOT / "tests" / "parity" / "evidence" / f"{day}-{manifest['commit']}-{suite}-small.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    return path


Compared = tuple[list[dict[str, Any]], dict[str, Path]]


def _compare(manifest: dict[str, Any], package: Path, case: str,
             tmp_path_factory: pytest.TempPathFactory) -> Compared:  # fmt: skip
    """L2-`case` compared, market by market: the daily value within the row's tolerance (L2-a
    relative 1e-8, L2-b relative 1e-6, L2-c absolute 0.01 of the currency) and every fill
    exact; with the runs."""
    cases, runs = [], {}
    for market in ("KR", "US"):
        where = tmp_path_factory.mktemp(f"l2{case}-{market}")
        run = runs[market] = _engine_l2a(manifest["l2"], package, market, where, case)
        daily = pd.read_parquet(run / "daily.parquet")
        ours = pd.Series(daily["nav_economic"].to_numpy() / 10 ** MINOR[market],
                         index=pd.to_datetime(daily["valuation_date"]))  # fmt: skip
        theirs = pd.read_parquet(OUT / f"L2{case}-{market}-nav.parquet").set_index("session_date")
        theirs = theirs["nav"].reindex(ours.index)
        gap = (ours - theirs).abs()
        rel = gap / theirs.abs()
        relative = NAV_REL.get(case)
        within = rel.max() <= relative if relative is not None else gap.max() <= VALUE_ABS
        bound = f"relative {relative}" if relative is not None else f"absolute {VALUE_ABS}"
        cases.append(
            {
                "id": f"L2-{case}-{market}-nav",
                "metric": "daily NAV",
                "n": len(ours),
                "max_abs": float(gap.max()),
                "max_rel": float(rel.max()),
                "tolerance": bound,
                "pass": bool(within),
            }
        )
        zf = pd.read_parquet(OUT / f"L2{case}-{market}-fills.parquet")
        zf = zf.groupby(["session_date", "instrument_id"])["qty"].sum()
        both = pd.concat({"ours": _engine_fills(run), "theirs": zf}, axis=1).fillna(0)
        diff = (both["ours"] - both["theirs"]).abs()
        cases.append(
            {
                "id": f"L2-{case}-{market}-fills",
                "metric": "fill quantities",
                "n": len(both),
                "max_abs": float(diff.max()),
                "max_rel": float((diff / both["theirs"].abs().clip(lower=1)).max()),
                "tolerance": "exact",
                "pass": bool((diff == 0).all()),
            }
        )
    return cases, runs


@pytest.fixture(scope="module")
def l2a(manifest: dict[str, Any], tmp_path_factory: pytest.TempPathFactory,
        l2_package: Path) -> tuple[list[dict[str, Any]], Path]:  # fmt: skip
    """L2-a compared: the cases, and the evidence file they are in."""
    cases, _ = _compare(manifest, l2_package, "a", tmp_path_factory)
    return cases, write_evidence(manifest, "L2-a", cases)


def _inputs(package: Path, market: str, run: Path) -> dict[str, Any]:
    """How many of #924's inputs L2-c went through in `market`, from the package, the engine's
    run and zipline's holdings; the fractions are those zipline settled at the previous close
    (#924 Decisions, 10). A split and a cash event on one ex-date is not in `small`
    (#924 Decisions, 11)."""
    ca = ds.dataset(package / "corporate_actions").to_table().to_pandas()
    ca = ca[ca["instrument_id"].str.startswith(f"{market}:")]
    ca = ca.assign(session_date=pd.to_datetime(ca["ex_date"]))
    events = pd.read_parquet(run / "account_events.parquet")["kind"].value_counts()
    fills = _engine_fills(run).reset_index()
    daily = pd.read_parquet(run / "daily.parquet")
    held = pd.read_parquet(OUT / f"L2c-{market}-held.parquet")
    bars = ds.dataset(package / "bars", partitioning="hive").to_table(
        columns=["instrument_id", "session_date", "volume", "market"]).to_pandas()  # fmt: skip
    zero = bars[(bars["market"] == market) & (bars["volume"] == 0)]
    zero = zero.assign(session_date=pd.to_datetime(zero["session_date"]))
    scaled = json.loads((OUT / "manifest.json").read_text("utf-8"))["markets"][market]["scaled"]
    shares = ca[ca["affects"] == "split_and_total"]
    return {
        "fractions_settled_at_previous_close": len(pd.read_parquet(
            OUT / f"L2c-{market}-fractions.parquet")),
        "share_changes": int(events.get("share_change", 0)),
        "cash_in_lieu": int(events.get("cash_in_lieu", 0)),
        "cash_dividends_held": int(events.get("dividend_entitlement", 0)),
        "delistings_closed": int(events.get("terminal_entitlement", 0)),
        "fills_on_an_ex_date": len(fills.merge(ca, on=["instrument_id", "session_date"])),
        "sessions_with_cash_below_zero": int((daily["cash"] < 0).sum()),
        "scaled_instruments_held": int(held["instrument_id"].isin(scaled).sum()),
        "zero_volume_bars_held": len(held.merge(zero, on=["instrument_id", "session_date"])),
        "split_and_cash_on_one_ex_date": len(shares.merge(ca[ca["affects"] == "total_only"],
                                                          on=["instrument_id", "session_date"])),
    }  # fmt: skip


@pytest.fixture(scope="module")
def l2c(manifest: dict[str, Any], tmp_path_factory: pytest.TempPathFactory,
        l2_package: Path) -> tuple[list[dict[str, Any]], dict[str, Path], Path]:  # fmt: skip
    """L2-c compared: the cases, the engine's runs, and the evidence file with the inputs."""
    cases, runs = _compare(manifest, l2_package, "c", tmp_path_factory)
    inputs = {m: _inputs(l2_package, m, run) for m, run in runs.items()}
    more = {"inputs": inputs, "not_compared": "a split and a cash dividend on one ex-date: "
            "not in synthetic small (#924 Decisions, 11; G-46, G-34; #1077)"}  # fmt: skip
    return cases, runs, write_evidence(manifest, "L2-c", cases, more)


def test_L2c_corporate_actions(l2c: tuple[list[dict[str, Any]], dict[str, Path], Path]  # noqa: N802
                               ) -> None:  # fmt: skip
    """8.1's L2-c: L2-a's rule over every instrument, so it holds through each split, cash
    dividend and delisting: the daily NAV within 0.01 of the currency and every fill equal, with
    the fraction a split leaves paid at the previous close on both sides (#924 Decisions, 10).
    By hand: 4 shares of US:T00110 and a 1-for-10 reverse split, previous close 272.75, leave 0
    shares and 0.4 x 272.75 x 10 = 1,091.00."""
    cases, runs, path = l2c
    for case in cases:
        print(f"{path.name} {case['id']}: n={case['n']} max_abs={case['max_abs']:.3g}"
              f" {case['tolerance']} pass={case['pass']}")  # fmt: skip
    assert [c["id"] for c in cases if not c["pass"]] == []
    events = pd.read_parquet(runs["US"] / "account_events.parquet")
    mine = events[(events["instrument_id"] == "US:T00110")
                  & (events["session_date"] == dt.date(2015, 6, 30))]  # fmt: skip
    assert mine.set_index("kind")["qty_delta"]["share_change"] == -4
    assert mine.set_index("kind")["amount_minor"]["cash_in_lieu"] == 109_100  # 1,091.00
    theirs = pd.read_parquet(OUT / "L2c-US-fractions.parquet").set_index("instrument_id")
    assert theirs.loc["US:T00110", ["held", "ratio", "prev_close", "cash"]].tolist() == [
        4, 10.0, 272.75, 1091.0]  # fmt: skip
    inputs = json.loads(path.read_text(encoding="utf-8"))["inputs"]
    assert inputs["US"]["fractions_settled_at_previous_close"] == 2
    assert inputs["KR"]["fractions_settled_at_previous_close"] == 0
    for key in ("cash_dividends_held", "delistings_closed", "sessions_with_cash_below_zero"):
        assert all(inputs[m][key] > 0 for m in inputs), key
    assert inputs["US"]["fills_on_an_ex_date"] > 0
    assert inputs["KR"]["scaled_instruments_held"] > 0
    assert inputs["KR"]["zero_volume_bars_held"] > 0
    assert all(inputs[m]["split_and_cash_on_one_ex_date"] == 0 for m in inputs)


def test_L2a_zero_cost(l2a: tuple[list[dict[str, Any]], Path]) -> None:  # noqa: N802
    """8.1's L2-a: month-end top 10 on `Returns(21)` at equal weight from 2015-03-02, each
    market, the costs 0 in this test alone: the daily NAV within 1e-8 relative on every engine
    session, and every fill's quantity, a delisted holding's close included, equal."""
    cases, path = l2a
    for case in cases:
        print(
            f"{path.name} {case['id']}: n={case['n']} max_abs={case['max_abs']:.3g}"
            f" max_rel={case['max_rel']:.3g} {case['tolerance']} pass={case['pass']}"
        )
    assert [c["id"] for c in cases if not c["pass"]] == []


#: zipline's cash in L2-b: each amount rounded to the minor unit by the engine's rule
#: (`parity.l2.round_minor`; #1090 Decisions, 1)
CASH_ROUNDING = (
    "each amount entering zipline's cash (Ledger._cash_flow) rounded once to the"
    " currency's minor unit, half away from zero, the engine's round_minor (5.6.1);"
    " a difference of design, not a defect of either engine (#1090 Decisions, 1)"
)
#: The same L2-b run with zipline's cash unrounded, measured on synthetic `small` on 2026-12-10
#: (#1090 Decisions, 1 and 2 (b)): what the rounding above takes away
UNROUNDED = {
    "US": {"nav_max_abs": 0.2961, "nav_max_rel": 2.19e-6, "fill_differences": 0},
    "KR": {"nav_max_rel": 1.35e-6, "sessions_beyond_tolerance": 20,
           "fill_differences": "KR:T00112 one share: -3,268 against -3,269 on 2019-09-02,"
                               " the reverse on 2019-10-04"},
    "capped_by_volume": {"KR": 33, "US": 1},
}  # fmt: skip


@pytest.fixture(scope="module")
def l2b(manifest: dict[str, Any], tmp_path_factory: pytest.TempPathFactory,
        l2_package: Path) -> tuple[list[dict[str, Any]], dict[str, Path], Path]:  # fmt: skip
    """L2-b compared: the cases, the engine's runs, and the evidence file with the orders
    zipline's volume limit carried over in each market (`parity.l2.capped`), how zipline's
    cash was rounded and the unrounded run's numbers."""
    cases, runs = _compare(manifest, l2_package, "b", tmp_path_factory)
    capped = {m: len(pd.read_parquet(OUT / f"L2b-{m}-capped.parquet")) for m in ("KR", "US")}
    more = {"preset_costs": manifest["l2"]["costs"], "capped_by_volume": capped,
            "cash_rounding": CASH_ROUNDING, "unrounded_run": UNROUNDED}  # fmt: skip
    return cases, runs, write_evidence(manifest, "L2-b", cases, more, PRESET_COSTS)


def test_L2b_costs_and_volume_cap(  # noqa: N802
    l2b: tuple[list[dict[str, Any]], dict[str, Path], Path],
) -> None:
    """8.1's L2-b: L2-a's run with the preset's own costs (5.6.15), 5 bp slippage, PerShare(0.001)
    and the same-bar cap at 10% of the bar's volume, its rest carried over: the daily NAV within
    1e-6 relative and every fill's quantity equal, with sessions where the cap held an order
    back, and an evidence file that says the costs came from the preset."""
    cases, _, path = l2b
    for case in cases:
        print(
            f"{path.name} {case['id']}: n={case['n']} max_abs={case['max_abs']:.3g}"
            f" max_rel={case['max_rel']:.3g} {case['tolerance']} pass={case['pass']}"
        )
    assert [c["id"] for c in cases if not c["pass"]] == []
    found = json.loads(path.read_text(encoding="utf-8"))
    assert found["costs"] == PRESET_COSTS
    assert found["preset_costs"] == {"cases": ["b"], "slippage_bps": 5.0, "volume_limit": 0.1,
                                     "per_share": 0.001}  # fmt: skip
    assert sum(found["capped_by_volume"].values()) > 0  # cases where the cap binds (8.1)
    assert found["cash_rounding"] == CASH_ROUNDING
    assert found["unrounded_run"] == UNROUNDED


def test_L2b_hand_calculation_decides_the_share(  # noqa: N802
    l2b: tuple[list[dict[str, Any]], dict[str, Path], Path],
) -> None:
    """8.1: the hand calculation decides (#1090 Decisions, 2 (a)). KR:T00112, decided
    2019-08-30 at the close 2,245 with 14,350 held, a tenth of the value: the engine's value is
    248,768,475 won, so 0.1 x 248,768,475 / 2,245 = 11,081.0011 and the order 11,081.0011 -
    14,350 = -3,268.9989 is cut toward 0 to -3,268 (5.6.15). zipline's unrounded cash gave
    248,768,426.5, 11,080.9990 and -3,269; in minor units it gives the engine's."""
    _, runs, _ = l2b
    day = dt.date(2019, 8, 30)
    daily = pd.read_parquet(runs["KR"] / "daily.parquet").set_index("valuation_date")
    value = int(daily.loc[day, "nav_economic"])
    assert value == 248_768_475
    target = 0.1 * value / 2_245
    assert round(target, 4) == 11_081.0011
    assert math.trunc(target - 14_350) == -3_268
    assert math.trunc(0.1 * 248_768_426.5 / 2_245 - 14_350) == -3_269  # the unrounded run
    orders = pd.read_parquet(runs["KR"] / "orders.parquet")
    made = orders[(orders["instrument_id"] == "KR:T00112") & (orders["event_kind"] == "created")
                  & (orders["session_date"] == day)]  # fmt: skip
    assert made[["side", "requested_qty", "decision_price"]].values.tolist() == [
        ["sell", 3_268, 2_245.0]]  # fmt: skip
    theirs = pd.read_parquet(OUT / "L2b-KR-nav.parquet").set_index("session_date")["nav"]
    assert theirs[pd.Timestamp(day)] == value  # zipline's value in minor units, the same
    zf = pd.read_parquet(OUT / "L2b-KR-fills.parquet")
    sold = zf[(zf["instrument_id"] == "KR:T00112")
              & (zf["session_date"] == pd.Timestamp(2019, 9, 2))]  # fmt: skip
    assert sold["qty"].sum() == -3_268


def test_L2_evidence_counts_the_instruments_left_out(  # noqa: N802
    l2a: tuple[list[dict[str, Any]], Path],
) -> None:
    """The evidence file says how many instruments the comparison universe left out, by reason
    and by market, as counts only (8.1; #901), and that the costs did not come from the
    preset."""
    found = json.loads(l2a[1].read_text(encoding="utf-8"))
    assert found["left_out"] == {r: sum(m[r] for m in LEFT_OUT.values()) for r in REASONS}
    assert found["left_out_by_market"] == LEFT_OUT
    assert "not by the preset" in found["costs"]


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
