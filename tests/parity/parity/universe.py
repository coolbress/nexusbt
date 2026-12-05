"""The comparison universe of L2-a and L2-c (spec 8.1, the L2-c row; #901): the instruments
left out whole, by reason. zipline has no knowledge time (ADR 0045), and a backtest is
path-dependent, so an instrument whose dividend terms are known late is in neither run.

This reads `corporate_actions` by TDS 5.11's rules with pandas alone: the engine side checks
it against the engine's own resolver (`tests/parity_compare/test_L2.py`).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow.dataset as ds

#: The reasons, in the order the L2-c row gives them: an instrument that meets both is
#: counted under the first.
REASONS = ("dividend_amount_after_ex_date", "dividend_changed_after_booked")
NEVER = pd.Timestamp.max.tz_localize("UTC")  # a cash amount not yet published (TDS 5.11)


def _versions(snapshot: Path, market: str) -> pd.DataFrame:
    """`market`'s cash distributions (`affects = total_only`), each version with its chain,
    its existence time `known` and its terms time `terms` (TDS 5.11 step 2)."""
    found = ds.dataset(Path(snapshot) / "corporate_actions").to_table().to_pandas()
    found = found[found["instrument_id"].str.startswith(f"{market}:")
                  & (found["affects"] == "total_only")].copy()  # fmt: skip
    roots = dict(zip(found["event_id"], found["revision_of"], strict=True))

    def root(event: str) -> str:
        while isinstance(roots.get(event), str):
            event = roots[event]
        return event

    found["chain"] = found["event_id"].map(root)
    times = found[["ts_announced", "ts_terms_available"]]
    found["known"] = times.min(axis=1).fillna(found["ts_effective"])
    found["terms"] = found["ts_terms_available"].fillna(found["known"])
    unpublished = found["cash_per_share"].isna() & found["ts_terms_available"].isna()
    found.loc[unpublished, "terms"] = NEVER
    return found.sort_values(["known", "event_id"])


def _at(versions: pd.DataFrame, cutoff: pd.Timestamp) -> pd.Series | None:
    """The version a chain's `versions` give at `cutoff`: the latest known by then."""
    seen = versions[versions["known"] <= cutoff]
    return None if seen.empty else seen.iloc[-1]


def _amount_after_ex_date(versions: pd.DataFrame) -> bool:
    """The version known at the start of the ex session has terms not yet published; a
    cancelled version waits for no amount."""
    first = _at(versions, versions["ts_effective"].min())
    if first is None or first["status"] == "cancelled":
        return False
    return bool(first["terms"] > first["ts_effective"])


def _changed_after_booked(versions: pd.DataFrame) -> bool:
    """An amount was booked from one version, at the later of its effect and its terms, and
    a version known after that gives another amount or cancels it (spec 5.3.3a (7)): any
    such version, also one a later version reverses, since each makes a correction."""
    for _, booked in versions[versions["status"] == "effective"].iterrows():
        at = max(booked["ts_effective"], booked["terms"])
        then = None if at == NEVER else _at(versions, at)
        if then is None or then["event_id"] != booked["event_id"]:
            continue
        later = versions[versions["known"] > at]
        cash = later["cash_per_share"] != booked["cash_per_share"]
        if ((later["status"] == "cancelled") | cash).any():
            return True
    return False


def left_out(snapshot: Path, market: str) -> dict[str, list[str]]:
    """The instruments of `market` that the L2 comparison leaves out, by reason, each id
    under the first reason it meets."""
    found: dict[str, list[str]] = {reason: [] for reason in REASONS}
    tests = dict(zip(REASONS, (_amount_after_ex_date, _changed_after_booked), strict=True))
    for instrument, chains in _versions(snapshot, market).groupby("instrument_id"):
        for reason, test in tests.items():
            if any(test(v) for _, v in chains.groupby("chain")):
                found[reason].append(str(instrument))
                break
    return found
