"""The cost formulas of one fill (spec 5.6.8; T3.8, #1085): each component a separate cash
deduction at the fill's raw price, kept before its rounding and booked as an integer of the
minor unit. The loop calls these; the tables and the packs reach them as values (2.5).

Amounts are in the currency's own unit (won, dollars), quantities in shares. κ, the
sensitivity multiplier (0, 1, 2), multiplies every component.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from datetime import date, timedelta

import numpy as np

from nexusbt.accounting._state import F64, round_minor
from nexusbt.contracts import CostTableError

#: Fewer pairs of sessions than this with a high, a low and a close: `hs` is the floor (5.6.8).
MIN_PAIRS = 10


@dataclass(frozen=True, slots=True)
class Components:
    """One fill's cost components before rounding, the six of 5.6.8 and 5.9.1."""

    commission: float = 0.0
    tax: float = 0.0
    spread: float = 0.0
    impact: float = 0.0
    other: float = 0.0
    bps: float = 0.0

    def __add__(self, more: Components) -> Components:
        return Components(*(getattr(self, f.name) + getattr(more, f.name) for f in fields(self)))

    @property
    def unrounded(self) -> float:
        """The sum before rounding, in the currency's unit; the event's `cost_unrounded` is it
        in minor units, as `amount_unrounded` is."""
        return float(sum(getattr(self, f.name) for f in fields(self)))

    def minor(self, minor_unit: int) -> dict[str, int]:
        """Each component rounded once to an integer of the minor unit, half up (5.6.1; a
        pack's `[rounding]` per component is T3.23's)."""
        names = [f.name for f in fields(self)]
        scaled = np.array([getattr(self, n) for n in names]) * 10.0**minor_unit
        return dict(zip(names, round_minor(scaled).tolist(), strict=True))


def bps(notional: float, b_side: float, kappa: float = 1.0) -> Components:
    """`bps = κ·N·b_side/1e4`, the user's fixed bp for the fill's market and side. A sale's
    amount, like a buy's, is read by its size: every component is a deduction."""
    return Components(bps=kappa * abs(notional) * b_side / 1e4)


def per_share(qty: int, per: float, minimum: float, kappa: float = 1.0) -> Components:
    """`commission = κ·max(min, q·c)`."""
    return Components(commission=kappa * max(minimum, abs(qty) * per))


def statutory(notional: float, tax_bps: float, other_bps: float, kappa: float = 1.0) -> Components:
    """The statutory rows' `tax` and `other`, booked on top of a profile (#1085 Decision 5)."""
    size = abs(notional)
    return Components(tax=kappa * size * tax_bps / 1e4, other=kappa * size * other_bps / 1e4)


def impact(price: float, sigma: float, adv: float, q_before: int, qty: int, *, y: float = 0.5,
           a2: float = 0.5, a3: float = 1.0, kappa: float = 1.0) -> float:  # fmt: skip
    """The fill's marginal part of the session's impact for its instrument and side:
    `kappa P Y sigma^a3 (Q_after (Q_after/ADV)^a2 - Q_before (Q_before/ADV)^a2)` (#311). Fills split
    within a session pay, together, what one fill of their sum pays. Quantities by their size;
    the result has κ in it already."""
    before = abs(q_before)
    after = before + abs(qty)
    moved = after * (after / adv) ** a2 - before * (before / adv) ** a2
    return float(kappa * price * y * sigma**a3 * moved)


def realistic(notional: float, *, commission_bps: float, min_amount: float, tax_bps: float,
              other_bps: float, half_spread_bps: float, impact_cost: float,
              kappa: float = 1.0) -> Components:  # fmt: skip
    """The `realistic` row: table commission (with its minimum), tax and other, the ½ spread,
    and the impact `impact()` gave, κ already in it. The table's tax and other are the
    statutory charges. The amount is read by its size."""
    size = abs(notional)
    return Components(
        commission=kappa * max(min_amount, size * commission_bps / 1e4),
        tax=kappa * size * tax_bps / 1e4,
        other=kappa * size * other_bps / 1e4,
        spread=kappa * size * half_spread_bps / 1e4,
        impact=impact_cost,
    )


def abdi_ranaldo(high: F64, low: F64, close: F64) -> float:
    """`S_t` over the window's sessions in order (t-21..t-1): the mean of
    `4 (c_j - eta_j)(c_j - eta_{j+1})` over the pairs whose terms are all there (a high and a
    low on both sessions, a close on the first), then `sqrt(max(mean, 0))` (Abdi and Ranaldo
    2017, equation 10). NaN under `MIN_PAIRS` pairs. A price at or below 0 is no price."""
    with np.errstate(divide="ignore", invalid="ignore"):
        eta, c = (np.log(high) + np.log(low)) / 2, np.log(close)
    terms = 4 * (c[:-1] - eta[:-1]) * (c[:-1] - eta[1:])
    terms = terms[np.isfinite(terms)]  # a pair with a missing or non-positive price
    if terms.size < MIN_PAIRS:
        return math.nan
    return math.sqrt(max(float(terms.mean()), 0.0))


def half_spread_bps(high: F64, low: F64, close: F64, floor: float,
                    cap: float) -> tuple[float, bool]:  # fmt: skip
    """`hs = clip(½·S_t·1e4, floor, cap)`, and whether the floor stood in for the estimate (a
    `spread_floor_fills` fill): too few pairs, or no high and low."""
    s = abdi_ranaldo(high, low, close)
    if math.isnan(s):
        return floor, True
    return min(max(0.5 * s * 1e4, floor), cap), False


def sigma(close: F64) -> float:
    """`sigma_t`: the standard deviation (ddof 1) of the daily log returns of the closes given,
    t-21..t-1 for the returns of t-20..t-1. NaN with fewer than two returns; a close at or
    below 0 is no price."""
    with np.errstate(divide="ignore", invalid="ignore"):
        returns = np.diff(np.log(close))
    returns = returns[np.isfinite(returns)]
    return float(np.std(returns, ddof=1)) if returns.size >= 2 else math.nan


@dataclass(frozen=True, slots=True)
class CostRow:
    """A row of a 4.7 cost table: `market` is a price group or `*`, `valid_to` exclusive and
    None while the row has no end."""

    country: str
    market: str
    side: str
    component: str
    bps: float
    min_amount: float
    valid_from: date
    valid_to: date | None
    verified: bool


def coverage_gaps(rows: Iterable[CostRow], country: str, groups: Sequence[str], start: date,
                  end: date) -> list[tuple[str, int, str, str]]:  # fmt: skip
    """The (country, year, side, component) that `realistic` needs and `verified` rows of
    `country` leave without a row on some day of `start..end`, for any of its price groups:
    commission on both sides, tax on a sale (5.6.8, 4.7)."""
    verified = [r for r in rows if r.verified and r.country == country]
    needs = [("buy", "commission"), ("sell", "commission"), ("sell", "tax")]
    gaps: set[tuple[str, int, str, str]] = set()
    for group in groups:
        for side, component in needs:
            after = end + timedelta(days=1)  # a row without an end reaches past the run
            spans = [
                (r.valid_from, r.valid_to or after)
                for r in verified
                if r.market in (group, "*") and (r.side, r.component) == (side, component)
            ]
            day = start  # walk the covered spans forward; a day none covers is a gap
            while day <= end:
                reach = max((to for since, to in spans if since <= day < to), default=None)
                if reach is None:
                    gaps.add((country, day.year, side, component))
                    day = date(day.year + 1, 1, 1)
                else:
                    day = max(reach, day + timedelta(days=1))
    return sorted(gaps)


def check_coverage(rows: Iterable[CostRow], country: str, groups: Sequence[str], start: date,
                   end: date) -> None:  # fmt: skip
    """E23 before the run where `realistic` meets a gap: an unverified table is refused, not
    read as zero (5.6.8, 4.7)."""
    gaps = coverage_gaps(rows, country, groups, start, end)
    if gaps:
        listed = ", ".join(f"({c}, {y}, {s}, {k})" for c, y, s, k in gaps)
        raise CostTableError(
            what=f"the cost table has no verified rows for {listed}", where="costs/*.csv",
            why="realistic costs need every component",
            fix="use bps(), or add verified rows to costs/*.csv", more="spec 5.6.8",
            layer="config — nexusbt.toml [costs] profile = 'realistic'",
        )  # fmt: skip
