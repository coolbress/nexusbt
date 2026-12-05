"""5.6.13's one terminal-value function of a delisting (T2.7a, #907).

It lives in `contracts` (2.3) so that accounting and the labels call the same formula with
2.5's arrows as they are, and it imports nothing: its caller passes what it has resolved, the
price factors of the events since the reference date among them.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexusbt.contracts import AccountingDataError, DelistingPolicy, UnknownInclusionPolicy


class TerminalBasis(StrEnum):
    """Which of 5.6.13's bases gave the amount."""

    OBSERVED_INCLUSIVE = "observed_inclusive"  # (a)
    OBSERVED_EXCLUSIVE = "observed_exclusive"  # (b)
    POLICY = "policy"  # (c)
    INCLUSION_UNKNOWN = "inclusion_unknown"  # (d), read on the conservative side


@dataclass(frozen=True, slots=True)
class HeldPath:
    """What a holding's path gives the terminal value, resolved by the caller (5.6.13).

    `ends` is the open of the terminal session x, where the holding is removed. From after
    `ref_date` until before x: `unit_factor` is the product of the price factors of the
    share-unit events, so `ref_units = ref_price * unit_factor`, and `cash_factor` that of the
    cash distributions, so `ref* = ref_units * cash_factor`. `booked` is the sum of the cash
    distributions already booked for the instrument after `last_trading_date`, in the
    holding's sign; 0 when there is none."""

    ends: dt.datetime
    unit_factor: float = 1.0
    cash_factor: float = 1.0
    booked: float = 0.0


@dataclass(frozen=True, slots=True)
class TerminalRule:
    """The two `[delisting]` settings the terminal value reads: `policy` and
    `unknown_inclusion`."""

    policy: DelistingPolicy
    unknown_inclusion: UnknownInclusionPolicy


def terminal_value(
    q: float,
    held_path: HeldPath,
    delisting_row: Mapping[str, Any],
    policy: TerminalRule,
    as_of: dt.datetime,
) -> tuple[float | None, dt.datetime, TerminalBasis | None]:
    """5.6.13: the terminal amount of `q` units held into a delisting (negative for a short:
    an obligation), the instant it is known, and its basis. `delisting_row` is the TDS 5.13
    row. An observed return is known at `ts_value_available`, else `ts_exit_known`, else x's
    open; a policy value from x's open. Before that instant, at `as_of`, the amount and the
    basis are None: an entitlement of unknown amount (INV-01)."""
    row, ref_units = delisting_row, delisting_row["ref_price"] * held_path.unit_factor
    # `last_price` reads no observed return: (c) at 0 whatever the status (#924 Decisions, 2)
    observed = row["exit_value_status"] == "observed" and policy.policy != "last_price"
    known: dt.datetime = held_path.ends
    if observed:
        known = row.get("ts_value_available") or row.get("ts_exit_known") or known
    if as_of < known:  # nothing of the row's value is read before it is public
        return None, known, None
    if observed:
        if row.get("ret_observed") is None:
            raise _stopped(row, "ret_observed", "is null on an observed row")
        flag = row.get("ret_observed_includes_distributions")
        basis = TerminalBasis.OBSERVED_INCLUSIVE if flag else TerminalBasis.OBSERVED_EXCLUSIVE
        if flag is None and held_path.booked:  # (d): no guessing which of (a) and (b)
            if policy.unknown_inclusion == "error":
                unknown = "is null with a distribution after the last trading date"
                raise _stopped(row, "ret_observed_includes_distributions", unknown)
            # the reading that leaves less sleeve value: (a)'s total is the observed one,
            # (b)'s that and the distributions, so a long reads (a) and a short (b)
            flag, basis = q > 0, TerminalBasis.INCLUSION_UNKNOWN
        # (a): the observed total holds the distributions already booked; (b): it does not
        amount = q * ref_units * (1 + row["ret_observed"]) - (held_path.booked if flag else 0.0)
    else:  # (c): the policy's return on the capital left after the distributions
        basis = TerminalBasis.POLICY
        amount = q * ref_units * held_path.cash_factor * (1 + _policy_return(row, policy))
    return amount, known, basis


def _policy_return(row: Mapping[str, Any], policy: TerminalRule) -> float:
    """The table's column for an exit that was not observed; an unobserved row's null range
    is `ret_lo = -1`, `ret_hi = 0` (5.6.13 "A null range"), an estimated row's is E13."""
    if policy.policy in ("observed_only", "last_price"):
        return 0.0
    for name, assumed in (("lo", -1.0), ("hi", 0.0)):
        if policy.policy == name:
            if row.get(f"ret_{name}") is not None:
                return float(row[f"ret_{name}"])
            if row["exit_value_status"] == "estimated":  # the producer owed it (#907)
                under = f"is null on an estimated row under [delisting] policy = '{name}'"
                raise _stopped(row, f"ret_{name}", under)
            return assumed
    if row.get("ret_policy") is None:
        under = "is null under [delisting] policy = 'observed_then_policy'"
        raise _stopped(row, "ret_policy", under)
    return float(row["ret_policy"])


def _stopped(row: Mapping[str, Any], column: str, what: str) -> AccountingDataError:
    from nexusbt.contracts import AccountingDataError

    key = row.get("delisting_id")
    no_range = ", or set [delisting] policy = 'observed_then_policy' or 'observed_only'"
    fixes = {
        "ret_lo": no_range,
        "ret_hi": no_range,
        "ret_policy": ", or set [delisting] policy = 'observed_only', 'lo' or 'hi'",
        "ret_observed": "; no [delisting] policy reads an observed row without it",
        "ret_observed_includes_distributions":
            ", or set [delisting] unknown_inclusion = 'conservative'",
    }  # fmt: skip
    return AccountingDataError(
        what=f"delisting {key}: {column} {what}",
        where=f"table delistings, key delisting_id={key}, column {column}",
        why="the terminal value of a held delisting cannot be computed without it (5.6.13)",
        fix=f"ask the producer for {column}{fixes[column]}",
        more="spec 5.6.13; TDS 5.13", layer=f"data — delistings / column {column}",
        subject="delistings",
    )  # fmt: skip
