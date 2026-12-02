"""The forms of 3.9's format rules (T3.13d, #920), cases 2, 3 and 4 of its "Cases to cover"."""

from __future__ import annotations

import datetime as dt

import pytest

from nexusbt.api._text import MINUS, count, decimals, figure, money, not_built, pct
from nexusbt.research._metrics import Value, metrics

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("ratio", "text"),
    [
        (-0.00002, f"{MINUS}0.0020%"),  # a drawdown of -0.00002 is not 0.0% or -0.0%
        (-0.0, "0.0%"),  # the float -0.0 reads as an exact zero
        (0.0, "0.0%"),
        (-0.317, f"{MINUS}31.7%"),
        (0.000499, "0.050%"),  # just under 0.05%: two significant digits
        (0.0005, "0.1%"),  # 0.05% itself: one decimal
    ],
)
def test_a_small_value_keeps_its_sign_and_is_never_minus_zero(ratio: float, text: str) -> None:
    """When a value is small and not 0, then it never reads 0.0% or -0.0%."""
    assert pct(ratio) == text


def test_a_figure_with_no_value_prints_its_reason_never_nan_or_inf() -> None:
    """When a series has nothing held or one date, then each of the six reads n/a (reason)."""
    days = [dt.date(2024, 1, 1) + dt.timedelta(d) for d in range(40)]
    flat = metrics(days, [10**9] * 40, [0.0] * 39, [])
    one = metrics([dt.date(2024, 1, 2)], [10**9], [], [])
    for found in (flat, one):
        for name in ("period_return", "cagr", "volatility", "sharpe", "sharpe_se", "max_drawdown",
                     "turnover"):  # fmt: skip
            text = figure(getattr(found, name), "dec2" if name.startswith("sharpe") else "pct")
            assert "nan" not in text.lower()
            assert "inf" not in text.lower()
    assert figure(flat.sharpe, "dec2") == "n/a (zero variance)"
    assert figure(one.cagr) == "n/a (one valuation date)"
    assert figure(Value(float("nan"))) == "n/a (no finite value)"
    assert figure(Value(float("inf"))) == "n/a (no finite value)"


def test_decimals_count_and_not_built_forms() -> None:
    assert decimals(0.624) == "0.62"
    assert decimals(-0.001) == "0.00"
    assert decimals(-1.234) == f"{MINUS}1.23"
    assert count(1612) == "1,612"
    assert not_built("T3.8") == "n/a (not built yet; available after ticket T3.8)"


def test_amounts_follow_the_currency() -> None:
    """When the run is in KRW, then an integer with commas; in USD, two decimals."""
    assert money(1_000_000_000, "KRW") == "1,000,000,000"
    assert money(1_000_000, "USD") == "1,000,000.00"
    with pytest.raises(NotImplementedError, match="EUR"):
        money(5, "EUR")


def test_a_negative_amount_has_the_minus_sign_and_a_rounded_zero_has_none() -> None:
    assert money(-1234.5, "USD") == f"{MINUS}1,234.50"
    assert money(-0.4, "KRW") == "0"
    assert count(-5) == f"{MINUS}5"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_the_forms_refuse_a_value_that_is_not_finite(bad: float) -> None:
    """A caller that skips `figure` gets an error, never `nan%` or `inf`."""
    for form in (pct, decimals, lambda x: money(x, "USD")):
        with pytest.raises(ValueError, match="no printed form"):
            form(bad)
