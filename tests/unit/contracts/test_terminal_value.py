"""Spec 5.6.13: the one shared terminal-value function of a delisting (T2.7a, #907).

The numbers are 5.6.13's own: a liquidating distribution of 15.10 a share and a reference
price of 15.13 (G-55's pair), held 10 shares, so 151.00 booked and 151.30 at the reference
price; counted twice they would be the 302.30 the section names.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from nexusbt import contracts
from nexusbt.contracts import (
    AccountingDataError,
    DelistingPolicy,
    HeldPath,
    TerminalBasis,
    TerminalRule,
    UnknownInclusionPolicy,
    terminal_value,
)

pytestmark = pytest.mark.unit

X = dt.datetime(2021, 3, 2, 0, 0, tzinfo=dt.UTC)  # the open of the terminal session x
LATER = X + dt.timedelta(days=60)
PLAIN = HeldPath(X)
PAID = HeldPath(X, cash_factor=0.03 / 15.13, booked=151.00)  # 15.10 of 15.13 paid out
A, B, C, D = TerminalBasis


def rule(policy: str = "observed_then_policy", unknown: str = "conservative") -> TerminalRule:
    return TerminalRule(DelistingPolicy(policy), UnknownInclusionPolicy(unknown))


def row(status: str = "observed", **cells: Any) -> dict[str, Any]:
    base = {"delisting_id": "D1", "ref_price": 15.13, "exit_value_status": status,
            "ret_observed": 0.0 if status == "observed" else None,
            "ret_observed_includes_distributions": None, "ts_value_available": None,
            "ts_exit_known": None, "ret_policy": -0.3, "ret_lo": -0.6, "ret_hi": -0.1}  # fmt: skip
    return base | cells


def value(q: float, path: HeldPath, found: dict[str, Any], *given: str) -> tuple[Any, ...]:
    amount, known, basis = terminal_value(q, path, found, rule(*given), LATER)
    return (None if amount is None else round(amount, 6)), known, basis


def test_bases_a_to_d() -> None:
    """5.6.13 (a) to (d). (a) inclusive: `q·ref_units·(1+r)` less the distributions already
    booked, not cut when negative. (b) exclusive: `q·ref_units·(1+r)`, the distribution factor
    not multiplied in. (c) policy: `q·ref*·(1+r)`. (d) inclusion unknown with a distribution:
    the reading that leaves less sleeve value, a long (a) and a short (b), or E13 under
    `unknown_inclusion = "error"`. `ref_units` takes the share-unit factors alone."""
    inclusive: dict[str, Any] = {"ret_observed_includes_distributions": True}
    exclusive: dict[str, Any] = {"ret_observed_includes_distributions": False}
    assert value(10, PAID, row(**inclusive)) == (0.30, X, A)  # 151.30 - 151.00, never 302.30
    assert value(10, PAID, row(ret_observed=-0.5, **inclusive)) == (-75.35, X, A)
    assert value(10, PAID, row(**exclusive)) == (151.30, X, B)
    assert value(10, PAID, row("estimated", ret_policy=0.0)) == (0.30, X, C)  # on ref*, not (b)
    assert value(10, PAID, row()) == (0.30, X, D)  # a long: (a), total 151.30
    short = HeldPath(X, cash_factor=PAID.cash_factor, booked=-151.00)
    assert value(-10, short, row()) == (-151.30, X, D)  # a short: (b), total -302.30 to repay
    assert value(-10, short, row(**inclusive)) == (-0.30, X, A)
    assert value(10, PLAIN, row()) == (151.30, X, B)  # no distribution: nothing is unknown
    with pytest.raises(AccountingDataError) as stopped:
        value(10, PAID, row(), "observed_then_policy", "error")
    assert str(stopped.value).splitlines()[2:6:3] == [
        "  what   delisting D1: ret_observed_includes_distributions is null with a distribution "
        "after the last trading date",
        "  fix    ask the producer for ret_observed_includes_distributions, or set [delisting] "
        "unknown_inclusion = 'conservative'",
    ]
    split = HeldPath(X, unit_factor=0.5, cash_factor=0.9)  # a 2:1 split, then 10% paid out
    assert value(20, split, row(ret_observed=0.1, **exclusive)) == (166.43, X, B)
    assert value(20, split, row("unobserved"), "observed_only") == (136.17, X, C)


def test_policy_table() -> None:
    """5.6.13's table: an observed row takes `ret_observed` under every policy; an estimated
    or unobserved one `ret_policy` (E13 when null), 0, `ret_lo` or `ret_hi`. An unobserved
    row's null range is `ret_lo = -1`, `ret_hi = 0`; an estimated row's is E13 under the policy
    that reads it. The policies are the 3.11 key's, no other; the preset's `last_price` reads
    no observed return, 0 for every status (#924 Decisions, 2)."""
    table = {"observed_then_policy": -0.3, "observed_only": 0.0, "lo": -0.6, "hi": -0.1}
    assert set(table) | {"last_price"} == {p.value for p in contracts.DelistingPolicy}
    for status in ("observed", "estimated", "unobserved"):
        assert value(10, PLAIN, row(status, ret_observed=0.2), "last_price") == (151.30, X, C)
    for policy, r in table.items():
        assert value(10, PLAIN, row(ret_observed=0.2), policy) == (181.56, X, B)
        for status in ("estimated", "unobserved"):
            expected = round(10 * 15.13 * (1 + r), 6)
            assert value(10, PLAIN, row(status), policy) == (expected, X, C)
    bare = row("unobserved", ret_policy=None, ret_lo=None, ret_hi=None)
    assert value(10, PLAIN, bare, "lo") == (0.0, X, C)
    assert value(10, PLAIN, bare, "hi") == (151.30, X, C)
    assert value(10, PLAIN, bare, "observed_only") == (151.30, X, C)
    with pytest.raises(AccountingDataError) as stopped:
        value(10, PLAIN, bare)
    lines = str(stopped.value).splitlines()
    assert lines[0] == "AccountingDataError [E13] delistings"
    assert lines[2] == ("  what   delisting D1: ret_policy is null under [delisting] policy = "
                        "'observed_then_policy'")  # fmt: skip
    assert lines[5] == ("  fix    ask the producer for ret_policy, or set [delisting] policy = "
                        "'observed_only', 'lo' or 'hi'")  # fmt: skip
    for policy in ("lo", "hi"):  # an estimated row owes the range the policy reads (#907)
        gap = row("estimated", ret_lo=None, ret_hi=None)
        with pytest.raises(AccountingDataError) as stopped:
            value(10, PLAIN, gap, policy)
        lines = str(stopped.value).splitlines()
        assert lines[2] == (f"  what   delisting D1: ret_{policy} is null on an estimated row "
                            f"under [delisting] policy = '{policy}'")  # fmt: skip
        assert lines[5] == (f"  fix    ask the producer for ret_{policy}, or set [delisting] "
                            "policy = 'observed_then_policy' or 'observed_only'")  # fmt: skip
        assert value(10, PLAIN, gap, "observed_only") == (151.30, X, C)  # reads no range
    assert value(10, PLAIN, row("estimated", ret_lo=None), "hi") == (136.17, X, C)  # its own
    assert value(10, PLAIN, row("estimated", ret_hi=None), "lo") == (60.52, X, C)  # column only
    # An unobserved row with one end null keeps the end given and assumes the other (#1084
    # Decisions, 2): -0.6 given, 0 assumed.
    half = row("unobserved", ret_hi=None)
    assert value(10, PLAIN, half, "lo") == (60.52, X, C)
    assert value(10, PLAIN, half, "hi") == (151.30, X, C)
    for inverted, null in ((row("unobserved", ret_lo=0.5, ret_hi=None), "hi"),
                           (row("unobserved", ret_lo=None, ret_hi=-1.5), "lo")):  # fmt: skip
        for policy in ("lo", "hi"):  # both read the range, and there is none in order
            with pytest.raises(AccountingDataError) as stopped:
                value(10, PLAIN, inverted, policy)
            lines = str(stopped.value).splitlines()
            assert lines[5].startswith(f"  fix    ask the producer for ret_{null}, or set")
        assert value(10, PLAIN, inverted) == (105.91, X, C)  # `ret_policy`'s -0.3: no range
    assert lines[2] == ("  what   delisting D1: ret_lo is null, and the -1 the engine assumes "
                        "for it is above ret_hi = -1.5: no ordered range")  # fmt: skip
    for policy in table:  # an observed row without its return: E13 under every policy (#907)
        with pytest.raises(AccountingDataError) as stopped:
            value(10, PLAIN, row(ret_observed=None), policy)
        lines = str(stopped.value).splitlines()
        assert lines[2] == "  what   delisting D1: ret_observed is null on an observed row"
        assert lines[5] == ("  fix    ask the producer for ret_observed; no [delisting] policy "
                            "reads an observed row without it")  # fmt: skip


def test_amount_known_time() -> None:
    """5.6.13 "When the amount is known": an observed amount at `ts_value_available`, else
    `ts_exit_known`, else x's open; a policy value from x's open. Before that instant the
    function gives no amount and no basis, only the instant (INV-01)."""
    told, public = X - dt.timedelta(days=3), X + dt.timedelta(days=30)
    both = row(ts_exit_known=told, ts_value_available=public)
    assert value(10, PLAIN, both)[1] == public
    assert value(10, PLAIN, row(ts_exit_known=told))[1] == told
    assert value(10, PLAIN, row())[1] == X
    before, on = public - dt.timedelta(microseconds=1), public
    assert terminal_value(10, PLAIN, both, rule(), before) == (None, public, None)
    assert value(10, PLAIN, both) == (151.30, public, B)
    assert terminal_value(10, PLAIN, both, rule(), on)[1:] == (public, B)
    for unread in (row(ret_observed=None, ts_value_available=public),
                   row("estimated", ret_policy=None)):  # fmt: skip
        known = public if unread["exit_value_status"] == "observed" else X
        early = known - dt.timedelta(microseconds=1)  # a value not yet public stops nothing
        assert terminal_value(10, PLAIN, unread, rule(), early) == (None, known, None)
        with pytest.raises(AccountingDataError):
            terminal_value(10, PLAIN, unread, rule(), known)
    estimated = row("estimated", ts_value_available=public)  # a policy value: set at x
    assert terminal_value(10, PLAIN, estimated, rule(), X)[1:] == (X, C)
    assert terminal_value(10, PLAIN, estimated, rule(), X - dt.timedelta(1)) == (None, X, None)
