"""Spec 5.6.1 "Integer share arithmetic" (1) and (3), 5.6.10: a share ratio is exact, its
product an integer division (T3.9, #914). Expected values are written out by hand."""

from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
import pytest

from nexusbt.accounting import _ratios
from nexusbt.accounting._ratios import INT64_MAX, cash_in_lieu, convert, event_ratio
from nexusbt.accounting._state import round_minor
from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy

pytestmark = pytest.mark.unit
EXCLUDE, EXACT, LITERAL = DecimalRatioPolicy
NONE = Fraction(0)  # no fraction of a share left


def test_ratio_rule_examples() -> None:
    # 5.6.10's examples: a multiple of the ratio leaves no fraction; 7 shares 1:3 leave a
    # third of a new share, which a short pays.
    assert convert(16, Fraction(1, 8)) == (2, NONE)
    assert convert(7, Fraction(1, 3)) == (2, Fraction(1, 3))
    assert convert(-7, Fraction(1, 3)) == (-2, Fraction(1, 3))
    assert convert(0, Fraction(2, 1)) == (0, NONE)
    # The fraction's cash at the previous close in new-share terms: 1/3 x 1,000 / (1/3) won.
    third = Fraction(1, 3)
    assert round_minor(np.array([cash_in_lieu(7, third, third, 1000.0, 0)])).tolist() == [1000]
    assert round_minor(np.array([cash_in_lieu(-7, third, third, 1000.0, 0)])).tolist() == [-1000]
    # 0.9 of a new share after 1:100 at a previous close of 0.40 dollars: 36.00 (G-122 (b)).
    assert convert(90, Fraction(1, 100)) == (0, Fraction(9, 10))
    paid = cash_in_lieu(90, Fraction(9, 10), Fraction(1, 100), 0.40, 2)
    assert round_minor(np.array([paid])).tolist() == [3600]
    # The exact ratio is used as given, and reduced; a decimal beside it within 1e-12 agrees.
    assert event_ratio("e", 129, 100, None, EXCLUDE).ratio == Fraction(129, 100)
    assert event_ratio("e", 2, 6, 1 / 3, EXACT) == event_ratio("e", 1, 3, None, LITERAL)
    assert event_ratio("e", 1, 8, 0.125 * (1 + 0.9e-12), EXACT).ratio == Fraction(1, 8)
    assert event_ratio("e", 1, 8, 0.125 * (1 + 1.2e-12), EXCLUDE).cause == "ca_ratio_disagrees"
    # A cell of a float64 column is read as the float it is.
    assert event_ratio("e", None, None, np.float64(0.333), LITERAL).ratio == Fraction(333, 1000)
    # No fraction is inferred from a float (5.6.1): by default the event converts nothing.
    for num, den, cause in ((None, None, "ca_ratio_missing"), (1, 3, "ca_ratio_disagrees")):
        found = event_ratio("e", num, den, 0.333, EXCLUDE)
        assert (found.ratio, found.literal, found.cause) == (None, False, cause)
    # `literal`: the decimal as written, 5.6.1's two examples and an exponent written out.
    for decimal, ratio in ((0.333, Fraction(333, 1000)), (1.000004, Fraction(250001, 250000)),
                           (1e-05, Fraction(1, 100000)), (0.125, Fraction(1, 8))):  # fmt: skip
        found = event_ratio("e", None, None, decimal, LITERAL)
        assert (found.ratio, found.literal) == (ratio, True)
    # Under `literal` a disagreeing exact ratio is not used: the decimal is (G-53 (k)).
    assert event_ratio("e", 1, 8, 0.2, LITERAL).ratio == Fraction(1, 5)


def test_ratio_product_overflow_checked() -> None:
    # |q| x num is 1.2e19, past int64's 9.22e18, and the result fits: an int64 product would
    # have wrapped to a wrong holding.
    q = 4 * 10**18
    assert q * 3 > INT64_MAX
    assert convert(q, Fraction(3, 4)) == (3 * 10**18, NONE)
    assert convert(-q, Fraction(3, 4)) == (-3 * 10**18, NONE)
    assert convert(np.int64(q), Fraction(3, 4)) == (3 * 10**18, NONE)  # a cell of the column
    assert convert(q + 1, Fraction(3, 4)) == (3 * 10**18, Fraction(3, 4))
    # A holding the int64 column cannot take is refused, not wrapped.
    assert convert(INT64_MAX, Fraction(1, 1)) == (INT64_MAX, NONE)
    with pytest.raises(OverflowError, match="more than an int64 holds"):
        convert(q, Fraction(3, 1))


def test_invalid_exact_ratio_rejected_E13() -> None:  # noqa: N802 - plan T3.9's name
    # G-53 (j): 3/0. One part missing, zero or negative is E13 under every policy.
    for num, den in ((3, 0), (0, 1), (-2, -1), (2, None), (None, 5)):
        for policy in DecimalRatioPolicy:
            with pytest.raises(AccountingDataError, match="CA-7") as raised:
                event_ratio("CA-7", num, den, 2.0, policy)
            assert raised.value.code == "E13"
    # No usable exact ratio: E13 under `require_exact`; under `literal`, with nothing to read.
    for num, den, decimal in ((None, None, 0.125), (1, 8, 0.2)):
        with pytest.raises(AccountingDataError, match="no exact ratio, or one off"):
            event_ratio("CA-7", num, den, decimal, EXACT)
    with pytest.raises(AccountingDataError, match="no f64 ratio to read literally") as raised:
        event_ratio("CA-7", None, None, None, LITERAL, snapshot_id="synth-0001", producer="demo")
    # 5.6.1 (1) gives this case its own fix; 6.6 gives the layer line its shape.
    assert raised.value.parts["fix"] == ("use the default [corporate_actions] decimal_ratio ="
                                         " 'exclude_instrument', or a package with"
                                         " ratio_num/ratio_den")  # fmt: skip
    assert raised.value.layer == ("data — snapshot synth-0001 / corporate_actions / column"
                                  " ratio_num, ratio_den / producer demo")  # fmt: skip
    with pytest.raises(AccountingDataError, match="correct the row in the producer's package"):
        event_ratio("CA-7", 3, 0, None, EXCLUDE)
    # #914 Decisions, 10 (a): under `literal` a decimal that is no positive finite number
    # stops, where 0.0 once read as the ratio 0 and took a holding to nothing.
    for decimal, shown in ((0.0, "0.0"), (-0.5, "-0.5"), (math.nan, "nan"), (math.inf, "inf")):
        for plus_one in (False, True):  # a stock dividend's r is the decimal read, not 1 + r
            with pytest.raises(AccountingDataError) as raised:
                event_ratio("CA-7", None, None, decimal, LITERAL, plus_one=plus_one)
            assert raised.value.parts["what"] == (
                f"corporate action CA-7 has the decimal ratio {shown}, which is not a positive"
                " finite number")  # fmt: skip
    assert raised.value.layer == ("data — snapshot - / corporate_actions / column share_factor,"
                                  " ratio_new_per_old / producer -")  # fmt: skip
    why, fix = (raised.value.parts[k] for k in ("why", "fix"))
    assert why.startswith("a share ratio is a positive number")
    assert fix == "correct the row in the producer's package and build it again"


def test_literal_reads_share_factor_then_new_per_old() -> None:
    # #914 Decisions, 10 (b): `share_factor` first; without it, for a split-type kind,
    # `ratio_new_per_old`, and a stock dividend's or bonus issue's is `1 + r`.
    decimal_column = _ratios.decimal_column
    assert decimal_column("split", 0.333, 0.5) == (0.333, False)
    assert decimal_column("reverse_split", None, 0.125) == (0.125, False)
    assert decimal_column("stock_dividend", 1.1, 0.14) == (1.1, False)
    assert decimal_column("bonus_issue", None, 0.5) == (0.5, True)
    assert decimal_column("stock_dividend", None, None) == (None, False)
    # A stock or mixed merger's or a spin-off's is its `ratio_new_per_old`, a merger's
    # `share_factor` ending the old holding (5.6.12, 4.4-4, #1084); another kind has none.
    assert decimal_column("stock_merger", 0.0, 0.5) == (0.5, False)
    assert decimal_column("mixed_merger", 0.0, 0.5) == (0.5, False)
    assert decimal_column("spinoff", None, 0.25) == (0.25, False)
    with pytest.raises(NotImplementedError, match="ratio of a cash_merger"):
        decimal_column("cash_merger", None, 0.5)
    # (c): the 1 is added exactly. 1 + 0.14 as a float64 is 1.1400000000000001.
    assert repr(1 + 0.14) == "1.1400000000000001"
    found = event_ratio("e", None, None, 0.14, LITERAL, plus_one=True)
    assert (found.ratio, found.literal) == (Fraction(57, 50), True)
    assert convert(100, Fraction(57, 50)) == (114, NONE)
    # The exact ratio of a stock dividend is compared with `1 + r`, not with `r`.
    assert event_ratio("e", 57, 50, 0.14, EXACT, plus_one=True).ratio == Fraction(57, 50)
    assert event_ratio("e", 57, 50, 0.14, EXCLUDE).cause == "ca_ratio_disagrees"
