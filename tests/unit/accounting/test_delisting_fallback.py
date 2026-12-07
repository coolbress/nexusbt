"""Spec 4.5 F-13 and 5.6.13 on a synthetic package without `delistings`
(`degrade=["no_delistings"]`): an instrument that left gets an `unobserved` row built in memory,
and a holding into its exit takes 5.6.13's policy value, or E13 under the default."""

from __future__ import annotations

import dataclasses
import datetime as dt
import warnings
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import AccountingDataError, DelistingPolicy, TargetFrame
from nexusbt.data import CapabilityRequest, DataConfig, open_snapshot
from nexusbt.data._capabilities import said as said_of
from nexusbt.data._view import market_view
from nexusbt.execution import SimConfig, simulate
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit
NAME = "KR:T00006"  # the one KR name of this package that leaves: delisted on 2015-11-18


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_snapshot(tmp_path_factory.mktemp("f13") / "snap", preset="small", n_kr=6,
                         n_us=6, degrade=["no_delistings"])  # fmt: skip


def no_targets() -> TargetFrame:
    text = pa.string()
    schema = pa.schema([("decision_id", text), ("session_date", pa.date32()),
                        ("instrument_id", text), ("final_weight", pa.float64())])  # fmt: skip
    coverage = pa.table({"decision_id": pa.array([], pa.string()),
                         "n_tied_at_cutoff": pa.array([], pa.int32())})  # fmt: skip
    return TargetFrame(pa.Table.from_pylist([], schema=schema), coverage)


def test_F13_unobserved_synthesized(package: Path) -> None:  # noqa: N802 - plan T3.11's name
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        snapshot = open_snapshot(DataConfig(path=package),
                                 required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip
    # The fallback is used, counted per market and said once (E30, 4.4-5).
    assert [(f.id, f.dataset, f.market, f.count) for f in snapshot.fallbacks] == [
        ("F-13", "delistings", "KR", 1), ("F-13", "delistings", "US", 3)]  # fmt: skip
    assert [str(w.message).splitlines()[0] for w in said] == ["DataProfileWarning [E30] F-13"]
    sentence = ("fallback F-13 used: an exit with no delistings row read as unobserved, with the"
                " engine's assumed range (markets KR, US)")  # the owner's, 2026-12-07  # fmt: skip
    assert f"  what   {sentence}" in str(said[0].message).splitlines()
    assert sentence in snapshot._recorded()["assumptions"]
    one = [f for f in snapshot.fallbacks if f.market == "KR"]
    assert said_of(one) == [sentence.replace("(markets KR, US)", "(market KR)")]
    view = market_view(snapshot, "KR", dt.date(2015, 11, 2), dt.date(2015, 11, 30))
    (row,) = view.delistings
    k = view.instruments.index(NAME)
    last = int(np.flatnonzero(np.isfinite(view.close_price[:, k]))[-1])
    assert row == {
        "delisting_id": f"F-13:{NAME}", "instrument_id": NAME,
        "exit_date": dt.date(2015, 11, 18), "last_trading_date": dt.date(2015, 11, 16),
        "ref_date": dt.date(2015, 11, 16), "ref_price": float(view.close_price[last, k]),
        "exit_value_status": "unobserved", "ret_observed": None,
        "ret_observed_includes_distributions": None, "ret_policy": None, "ret_lo": None,
        "ret_hi": None, "policy_id": None, "pay_date": None, "handled_by_event_id": None,
        "ts_value_available": None, "ts_exit_known": None, "fallback": "F-13"}  # fmt: skip
    assert view.calendar[view.first + last] == dt.date(2015, 11, 16)
    # 10 shares held into its exit. The default reads `ret_policy`, null: E13, its fix the
    # policies, and no producer's name (#1084's criterion).
    shares = np.zeros(len(view.instruments), np.int64)
    shares[k] = 10
    start = dataclasses.replace(AccountState.start(len(shares), 0), qty=shares,
                                sellable_qty=shares)  # fmt: skip
    with pytest.raises(AccountingDataError) as stopped:
        simulate(no_targets(), view, SimConfig(), start, None)
    text = str(stopped.value)
    assert text.splitlines()[2:6] == [
        f"  what   delisting F-13:{NAME}: ret_policy is null under [delisting] policy ="
        " 'observed_then_policy'",
        f"  where  no delistings row for {NAME}: fallback F-13 built it from instruments",
        "  why    the terminal value of a held delisting cannot be computed without it"
        " (5.6.13)",
        "  fix    set [delisting] policy = 'observed_only', 'lo' or 'hi', or add a delistings"
        f" row for {NAME} to the package"]  # fmt: skip
    assert "nexusbt-synth" not in text
    assert "producer" not in text
    # `lo` and `hi` take the range the engine assumes on the capital left after the
    # liquidating distribution ex on 11-17, which is a receivable of its own (5.6.13 (c)):
    # -1 loses that capital, 0 keeps it, so `hi` and the distribution make 10 x `ref_price`.
    x = view.calendar.index(dt.date(2015, 11, 18)) - view.first
    for policy in ("lo", "hi"):
        config = SimConfig(delisting_policy=DelistingPolicy(policy))
        state = simulate(no_targets(), view, config, start, None).steps[x].state
        owed = state.receivable_amount_minor.tolist()
        assert (int(state.qty[k]), len(owed)) == (0, 1)  # the distribution's, paid later
        total = {"lo": owed[0], "hi": round(10 * row["ref_price"])}[policy]
        assert (state.cash_minor + owed[0], policy) == (total, policy)
