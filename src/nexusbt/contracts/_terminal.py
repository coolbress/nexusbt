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


#: The policy id a manifest records for a range the engine assumed (#1084 Decisions, 3).
ENGINE_ASSUMPTION = "engine_assumption"


def policy_source(row: Mapping[str, Any], policy: TerminalRule) -> tuple[str | None, str | None]:
    """Whose rule gave the value `terminal_value` takes for `row` under `policy` (5.6.13):
    the row's `policy_id`, or `ENGINE_ASSUMPTION` where the end read is a null one of an
    `unobserved` row's range, and which end, `ret_lo` or `ret_hi`, the engine assumed for it
    (#1084 Decisions, 2). None for an observed value and for `observed_only`'s and
    `last_price`'s fixed 0, which read no rule's return."""
    observed = row["exit_value_status"] == "observed" and policy.policy != "last_price"
    if observed or policy.policy in ("observed_only", "last_price"):
        return None, None
    end = f"ret_{policy.policy}" if policy.policy in ("lo", "hi") else "ret_policy"
    if row["exit_value_status"] == "unobserved" and end != "ret_policy" and row.get(end) is None:
        return ENGINE_ASSUMPTION, end
    named = row.get("policy_id")
    return (None if named is None else str(named)), None


def _policy_return(row: Mapping[str, Any], policy: TerminalRule) -> float:
    """The table's column for an exit that was not observed; an unobserved row's null end is
    `ret_lo = -1` or `ret_hi = 0` (5.6.13 "A null range"), the end given kept, and a range
    that assumption inverts is E13 (#1084 Decisions, 2); an estimated row's null end is E13."""
    if policy.policy in ("observed_only", "last_price"):
        return 0.0
    if policy.policy in ("lo", "hi"):
        given = {name: row.get(f"ret_{name}") for name in ("lo", "hi")}
        if row["exit_value_status"] == "estimated":  # nothing assumed: the producer owes it
            if (read := given[policy.policy]) is None:  # (#907)
                under = f"is null on an estimated row under [delisting] policy = '{policy.policy}'"
                raise _stopped(row, f"ret_{policy.policy}", under)
            return float(read)
        assumed = zip(given.values(), (-1.0, 0.0), strict=True)
        lo, hi = (float(v) if v is not None else a for v, a in assumed)
        if lo > hi and None in given.values():  # the end given beyond the one assumed
            null, other = ("lo", "hi") if given["lo"] is None else ("hi", "lo")
            side, end = ("above", lo) if null == "lo" else ("below", hi)
            inverted = (f"is null, and the {end:g} the engine assumes for it is {side}"
                        f" ret_{other} = {given[other]:g}: no ordered range")  # fmt: skip
            raise _stopped(row, f"ret_{null}", inverted)
        return lo if policy.policy == "lo" else hi
    if row.get("ret_policy") is None:
        under = "is null under [delisting] policy = 'observed_then_policy'"
        raise _stopped(row, "ret_policy", under)
    return float(row["ret_policy"])


def _stopped(row: Mapping[str, Any], column: str, what: str) -> AccountingDataError:
    from nexusbt.contracts import ID_COLUMN, AccountingDataError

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
    where = f"table delistings, key delisting_id={key}, column {column}"
    fix, more = f"ask the producer for {column}{fixes[column]}", "spec 5.6.13; TDS 5.13"
    if row.get("fallback") == "F-13":  # no row to ask for: the engine built it (4.5)
        name = row.get(ID_COLUMN)
        where = f"no delistings row for {name}: fallback F-13 built it from instruments"
        fix = "set [delisting] policy = 'observed_only', 'lo' or 'hi', or add a delistings row"
        fix += f" for {name} to the package"
        more = "spec 5.6.13 and 4.5 F-13; TDS 5.13"
    return AccountingDataError(
        what=f"delisting {key}: {column} {what}", where=where,
        why="the terminal value of a held delisting cannot be computed without it (5.6.13)",
        fix=fix, more=more, layer=f"data — delistings / column {column}",
        subject="delistings",
    )  # fmt: skip
