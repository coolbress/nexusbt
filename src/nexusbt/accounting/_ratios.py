"""Exact share ratios (spec 5.6.1 "Integer share arithmetic" (1) and (3), 5.6.10).

A share event's ratio is a rational number, its product with a quantity an integer division,
and the engine never infers a fraction from a float. Which instrument an event without an
exact ratio removes, and from when, is the snapshot's open (4.4-4) and T3.9b.
"""

from __future__ import annotations

import dataclasses
import functools
import math
from decimal import Decimal
from fractions import Fraction

import numpy as np

from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy

#: How far, relative, an exact ratio may be from its f64 column (TDS 5.11 A010, 4.4-4).
REL_TOL = 1e-12
INT64_MAX = 2**63 - 1


@dataclasses.dataclass(frozen=True, slots=True)
class EventRatio:
    """The ratio an event's quantities are converted by, reduced. `ratio` is None for an event
    without an exact ratio under `exclude_instrument`: nothing is converted, its instrument is
    out, and `cause` is 5.6.1's (`ca_ratio_missing`, `ca_ratio_disagrees`). `literal`: the
    ratio is the decimal as written, which the run counts as one E30 `ratio_decimal_literal`."""

    ratio: Fraction | None
    literal: bool = False
    cause: str | None = None


def event_ratio(event_id: str, ratio_num: int | None, ratio_den: int | None,
                decimal: float | None, policy: DecimalRatioPolicy, *,
                plus_one: bool = False, snapshot_id: str = "-",
                producer: str = "-") -> EventRatio:  # fmt: skip
    """5.6.1 (1) for one event that needs a ratio: which events do is the caller's to know (a
    capital reduction without one changes no quantity). `decimal` is the f64 column its exact
    ratio is the quotient of, None when the row has none; with `plus_one` the ratio is
    `1 + decimal` (`decimal_column`). E13: an exact ratio with one part missing or not
    positive; no usable exact ratio under `require_exact`; under `literal`, no decimal to
    read, or one that is not a positive finite number. `snapshot_id` and `producer` are the
    snapshot's id and its producer's name, for the error's `where` and `layer` lines (6.6);
    "-" where the caller has none."""
    e13 = functools.partial(_e13, event_id, snapshot_id, producer)
    if (ratio_num is None) != (ratio_den is None):
        raise e13("only one of ratio_num and ratio_den")
    if ratio_num is None or ratio_den is None:
        cause = "ca_ratio_missing"
    elif ratio_num <= 0 or ratio_den <= 0:
        raise e13(f"the exact ratio {ratio_num}/{ratio_den}, which is not positive")
    elif decimal is None or math.isclose(ratio_num / ratio_den, plus_one + decimal,
                                         rel_tol=REL_TOL):  # fmt: skip
        return EventRatio(Fraction(ratio_num, ratio_den))
    else:
        cause = "ca_ratio_disagrees"  # in doubt: handled as an event without one (#188)
    if policy is DecimalRatioPolicy.EXCLUDE_INSTRUMENT:
        return EventRatio(None, cause=cause)
    if policy is DecimalRatioPolicy.REQUIRE_EXACT:
        raise e13("no exact ratio, or one off its f64 column")
    if decimal is None:
        raise e13("no exact ratio and no f64 ratio to read literally", fix=FIX_LITERAL)
    if not (math.isfinite(decimal) and decimal > 0):  # 5.6.1 (1): a ratio is positive
        raise e13(f"the decimal ratio {float(decimal)!r}, which is not a positive finite number",
                  why="a share ratio is a positive number, and under decimal_ratio = 'literal'"
                  " the decimal is read as it is written (5.6.1)",
                  fix="correct the row in the producer's package and build it again",
                  column="share_factor, ratio_new_per_old")  # fmt: skip
    # `repr` is the shortest notation that reads back as the same float; `Decimal` writes an
    # exponent out, so 0.333 is 333/1000 and 1e-05 is 1/100000. The 1 of `1 + r` is added to
    # the fraction: as a float64 sum, 1 + 0.14 would read back as 1.1400000000000001.
    read = Fraction(Decimal(repr(float(decimal)))) + plus_one
    return EventRatio(read, literal=True, cause=cause)


#: The kinds 5.6.10 calls split-type; the last two gain `ratio_new_per_old` new shares a share.
SPLIT_TYPE = ("split", "reverse_split", "capital_reduction", "stock_dividend", "bonus_issue")


def decimal_column(kind: str, share_factor: float | None,
                   ratio_new_per_old: float | None) -> tuple[float | None, bool]:  # fmt: skip
    """`event_ratio`'s `decimal` and `plus_one` for a row (5.6.10, 4.6): `share_factor`, and
    where the row has none, for a split-type kind, `ratio_new_per_old`, to which a stock
    dividend or a bonus issue adds the old share. Another kind's ratio is 5.6.12's. A cell
    the row leaves null is given as None, never as NaN, which would count as a decimal."""
    # A merger's or a spin-off's: the new shares for one old (5.6.12, 4.4-4); a merger's
    # share_factor ends the old holding (5.6.10's q_e) and is no ratio.
    if kind in ("stock_merger", "mixed_merger", "spinoff"):
        return ratio_new_per_old, False
    if kind not in SPLIT_TYPE:
        raise NotImplementedError(f"the decimal ratio of a {kind}: 5.6.12")
    if share_factor is not None:
        return share_factor, False
    return ratio_new_per_old, ratio_new_per_old is not None and kind in SPLIT_TYPE[3:]


def convert(qty: int | np.int64, ratio: Fraction) -> tuple[int, Fraction]:
    """5.6.1 (3): `q' = sign(q) x ((|q| x num) div den)` and the fraction of a share left,
    `((|q| x num) mod den) / den`. The product is a Python integer, so it cannot wrap; a `q'`
    that an int64 column cannot hold is an `OverflowError`."""
    # `int`: a cell of an int64 column would multiply as an int64, and wrap.
    whole, left = divmod(abs(int(qty)) * ratio.numerator, ratio.denominator)
    if whole > INT64_MAX:
        raise OverflowError(f"{qty} shares by {ratio} is {whole}, more than an int64 holds")
    return (whole if qty >= 0 else -whole), Fraction(left, ratio.denominator)


def cash_in_lieu(qty: int, fraction: Fraction, ratio: Fraction, prev_close: float,
                 minor_unit: int) -> float:  # fmt: skip
    """5.6.10: the fraction's cash, `sign(q) x frac x prev_close_raw / ratio`, in minor units
    before its one rounding (a short pays it). `frac / ratio` is taken exactly, so the one
    float product is with the price."""
    sign = (qty > 0) - (qty < 0)
    return sign * float(fraction / ratio) * prev_close * 10.0**minor_unit


WHY = "share quantities are computed from the exact ratio only (5.6.1, TDS 5.11 A010)"
FIX = ("correct the row in the producer's package and build it again; a missing or disagreeing"
       " ratio follows [corporate_actions] decimal_ratio (5.6.1)")  # fmt: skip
#: 5.6.1 (1): "fix: the default `exclude_instrument`, or a package with the ratio", in the
#: words the open check (4.4-4) prints for the same case.
FIX_LITERAL = ("use the default [corporate_actions] decimal_ratio = 'exclude_instrument', or a"
               " package with ratio_num/ratio_den")  # fmt: skip


def _e13(event_id: str, snapshot: str, producer: str, what: str,
         fix: str = FIX, why: str = WHY,
         column: str = "ratio_num, ratio_den") -> AccountingDataError:  # fmt: skip
    return AccountingDataError(
        what=f"corporate action {event_id} has {what}",
        where=f"snapshot {snapshot} corporate_actions, event_id={event_id}",
        why=why,
        fix=fix,
        more="spec 5.6.1 and 5.6.10; tds check <package> --level full",
        layer=f"data — snapshot {snapshot} / corporate_actions / column {column}"
        f" / producer {producer}",
    )
