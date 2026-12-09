"""The golden cases check themselves (spec 8.2, T0.9).

A case is `cases/<id>.yaml`: its expected numbers are literals a person checked by hand. Next
to it, `check/<id>.py` reaches the same numbers by plain arithmetic and rounding, with no loops,
classes or engine imports, so it cannot grow into a second engine whose errors follow the
engine's. T-25 is the exception in layout: one `factors/<name>.yaml` per built-in factor, all
checked by `check/T-25.py`. These tests hold the check files to that shape and each case to its
check.
"""

from __future__ import annotations

import ast
import math
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent
CHECKS = sorted((GOLDEN / "check").glob("*.py"))
#: What a check file may not contain: loops of any kind, comprehensions among them, and classes.
LOOPS = (ast.For, ast.AsyncFor, ast.While, ast.comprehension, ast.ClassDef)
ENGINE = ("nexusbt", "nexusbt_tds")


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


def loops(path: Path) -> list[str]:
    """The loop and class nodes in the file at `path`."""
    return [type(node).__name__ for node in ast.walk(_tree(path)) if isinstance(node, LOOPS)]


def engine_imports(path: Path) -> list[str]:
    """The modules of the engine or the checker that the file at `path` imports."""
    names: list[str] = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            names.append(node.module)
    return [name for name in names if name.split(".")[0] in ENGINE]


def _case(case_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The case's yaml, and the rows its check file computes."""
    case = yaml.safe_load((GOLDEN / "cases" / f"{case_id}.yaml").read_text())
    rows = runpy.run_path(str(GOLDEN / "check" / f"{case_id}.py"), run_name="golden_check")["ROWS"]
    return case, list(rows)


def test_no_general_loops() -> None:
    assert CHECKS, "no check files under tests/golden/check"
    found = {path.name: loops(path) for path in CHECKS if loops(path)}
    assert not found, "check files are straight-line arithmetic (8.2)"


def test_checks_import_no_engine() -> None:
    assert CHECKS, "no check files under tests/golden/check"
    found = {path.name: engine_imports(path) for path in CHECKS if engine_imports(path)}
    assert not found, "a check computes its numbers without the engine (8.2)"


def test_case_G01_expected_present() -> None:  # noqa: N802 - the name spec 8.2 and T0.9 give
    case, rows = _case("G-01")
    assert case["id"] == "G-01"
    assert case["expected"], "G-01 has no expected rows"
    assert rows == case["expected"]


def nan_as_text(value: Any) -> Any:
    """`value` with every float NaN written "NaN", lists for tuples: NaN never equals itself."""
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    if isinstance(value, dict):
        return {k: nan_as_text(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [nan_as_text(v) for v in value]
    return value


#: The v3.1 cases M1 uses (T1.Gb): T-24 three-valued Filter, T-25 built-in factors, T-27 hash
#: tie-break. T-25 is one `factors/<name>.yaml` per built-in factor with `check/T-25.py`.
V31_M1 = ("T-24", "T-25", "T-27")
#: The 12 built-in factors of spec 3.4, each a file name under `factors/`.
BUILTIN_FACTORS = frozenset({
    "Returns", "DailyReturns", "SimpleMovingAverage", "ExponentialWeightedMovingAverage",
    "AverageDollarVolume", "AverageTradedValue", "AnnualizedVolatility", "RollingStd", "VWAP",
    "RSI", "MaxDrawdown", "Latest",
})  # fmt: skip


def _factor_cases() -> list[dict[str, Any]]:
    """T-25's expected rows: every case of every `factors/<name>.yaml`, its factor added."""
    rows: list[dict[str, Any]] = []
    for path in sorted((GOLDEN / "factors").glob("*.yaml")):
        doc = yaml.safe_load(path.read_text())
        assert doc["factor"] == path.stem, f"{path.name} names {doc['factor']}"
        rows.extend({"factor": doc["factor"], **case} for case in doc["cases"])
    return rows


def _by_term(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: (row["factor"], row["term"]))


@pytest.mark.parametrize("case_id", V31_M1)
def test_cases_v31_M1_expected_present(case_id: str) -> None:  # noqa: N802 - spec 10.1's name
    if case_id == "T-25":
        expected = _factor_cases()
        assert {row["factor"] for row in expected} == BUILTIN_FACTORS
        rows = runpy.run_path(str(GOLDEN / "check" / "T-25.py"), run_name="golden_check")["ROWS"]
        assert nan_as_text(_by_term(list(rows))) == nan_as_text(_by_term(expected))
        return
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The M1 time and pipeline cases (T1.G, spec 8.2): T-07 windows across a split and a reverse
#: split, T-09 symbol reuse, T-10 a start date on a holiday, T-11 ties under `tiebreak = "id"`,
#: T-12 the three forms of 12-1 momentum, T-15 a `price_factor` null event, T-20 a late bar under
#: `ready_delay`, T-23 the `every(n)` calendar anchor. G-TIME-LATE is the table of spec 8.4: a bar
#: two sessions late with no `ready_delay` (#353).
TIME_M1 = ("T-07", "T-09", "T-10", "T-11", "T-12", "T-15", "T-20", "T-23", "G-TIME-LATE")


@pytest.mark.parametrize("case_id", TIME_M1)
def test_time_cases_M1_expected_present(case_id: str) -> None:  # noqa: N802 - spec 10.1's name
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The cases the first backtest uses (T3.Gg, spec 8.2), a tuple that grows with each pull
#: request of the ticket until it holds every case the plan's 10.1 entry names: G-12 a cash
#: shortfall scales two buys and cancels the rest, G-60 the metrics of 5.7 by hand and PSR's
#: raw-kurtosis convention. One case a line, so a later pull request only adds lines.
FIRST_BACKTEST = (
    "G-12",
    "G-60",
    "G-61",  # drawdown boundaries: NAV_0 in the peak, equality recovers, calendar days
    "G-123",  # under one year the CAGR is n/a and the period return is given
    "G-131",  # one return, or one valuation date: n/a, nothing divides by zero
    "G-124",  # under one year: the label on volatility and Sharpe; the zero-variance bound
    "G-127",  # under one year turnover is the period's sum, not stretched to a year
    "G-137",  # a small value that is not 0 never prints as 0.0%
    "G-119",  # the thin backtest's metrics: compound CAGR, 252, zero variance, MDD, turnover
    "G-135",  # delisted in the period is always printed, zero included
    "G-120",  # the thin backtest's cash: sells fund buys, a shortfall scales, one rounding
    "G-133",  # a null lot takes the pack's; no lot anywhere, or a lot of 0, is E13
    "G-17",  # a 1:10 reverse split: whole shares, the fraction in cash, the NAV unmoved
    "G-122",  # the thin backtest's reverse splits, and an order a split rebases to nothing
    "G-138",  # a pending order's four quantities rebased at a split (INV-18)
    "G-18",  # a stock dividend: the new shares held and valued, sellable from the pay date
    "G-46",  # a split and a cash dividend on one ex-date: the dividend on the old holding
    "G-53",  # integer share arithmetic: exact ratios, no fraction inferred from a float
    "G-19",  # a cash dividend: a receivable from the ex-date, cash on the pay date
    "G-20",  # a dividend amount published late: out of nav_decision, in nav_economic
    "G-130",  # a dividend amount of 0.0 is booked; no amount with known terms is E13
    "G-48",  # a valuation gain without trades: the bridge is price_pnl alone and closes
    "G-54",  # the stale valuation price: a split or an ex-date in a halt moves no value
    "G-132",  # a read that fails after the run began: E14, aborted, nothing sealed
    "G-134",  # a long-only sleeve at 0 with nothing owed is ruined: n/a (ruin), not -100%
    "G-22",  # a delisting's terminal value under each policy: observed, policy, lo, hi
    "G-55",  # a distribution right before a delisting is counted once: 151.30, never 302.30
    "G-121",  # the thin backtest's delisting: no NAV jump at the removal, cash before the open
    "G-15",  # a new decision replaces a pending order: CANCELLED (replaced), one new order
    "G-30",  # the run ends with no forced liquidation: open orders and receivables reported
    "G-45",  # a split ratio amended before it takes effect: the amended version is used
    "G-16",  # a 2:1 split: the holding, a pending order and an exit's stop price rebased
    "G-34",  # a bonus issue's locked new shares; a paid capital reduction's receivable
    "G-129",  # a price of 0 or below is no price: no fill at it, no valuation from it
)


@pytest.mark.parametrize("case_id", FIRST_BACKTEST)
def test_cases_first_backtest_expected_present(case_id: str) -> None:
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The market execution and cash cases (T3.Ga, spec 8.2), read by the first part of M3a (T3.5a,
#: T3.5b). A tuple that grows with each pull request of the ticket until it holds the nine cases
#: the plan's 10.1 entry names. One case a line, so a later pull request only adds lines.
MARKET_EXECUTION = (
    "G-14",  # a halted order carried over, its age counting, EXPIRED after 20 sessions
    "G-10",  # the volume cap's remainder carried over 3 sessions; the cap bounds what remains
    "G-31",  # a null open: blocked(no_open), carried over, filled at the next open
    "G-11",  # a new listing's ADV: 9 sessions count -> capacity_unknown; 10 -> fills
    "G-41",  # the buy cash allocation with the minimum commission: 995 fill, 5 cancelled
    "G-13",  # KR price limits: an open buy at U and a locked-down close sell blocked, filled next
    "G-112",  # locked_up absent: a close at U blocks the close buy; one tick under fills
    "G-113",  # a new listing's first session: no U or D, capacity_unknown with new_listing
    "G-114",  # liquidation trading: no U or D, both sells fill; normal: both blocked(limit_down)
)


@pytest.mark.parametrize("case_id", MARKET_EXECUTION)
def test_cases_market_execution_expected_present(case_id: str) -> None:
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The accounting cases of M3a (T3.Gc, spec 8.2), a tuple that grows with each pull request of
#: the ticket until it holds the thirteen the plan's 10.1 entry names. One case a line, so a
#: later pull request only adds lines.
ACCOUNTING = (
    "G-42",  # a recovery published in December: out of decision_value in October and November
    "G-23",  # a delisting after a long halt: the stale close until x, removed at x's start
    "G-21",  # no pay date: paid on the declared date, or the first session on or after it
    "G-111",  # a pay date before the ex-date: cash at the start of the ex-date session
    "G-35",  # a return of capital and a net dividend are not withheld; a gross one is
    "G-43",  # an amended amount: the difference booked the session after it is known
    "G-44",  # a cancelled dividend: the receivable reversed, nothing paid
    "G-24",  # stock and mixed mergers: whole shares by integer division, the rest in cash
    "G-25",  # an exchange offer: E12 under fail when held, cash at the adjustment when allowed
    "G-26",  # two rights lapses: counted and summed; E12 under fail
    "G-47",  # a rights lapse: the price drop is recorded, the quantity stays
    "G-115",  # a spun-off holding at 0 until its first bar; one E30, unvalued_holdings 2
    "G-49",  # a fee: one share cancelled; the drag is direct cost plus path effect
)


@pytest.mark.parametrize("case_id", ACCOUNTING)
def test_cases_accounting_expected_present(case_id: str) -> None:
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The v3.1 cases of M3a (T3.Gd, spec 8.2), a tuple that grows with each pull request of the
#: ticket until it holds G-56, G-58, G-59 and G-66. One case a line, so a later pull request
#: only adds lines.
V31_M3A = (
    "G-58",  # each cost component rounded once by its own rule; the bridge's rounding line
    "G-59",  # the small-trade threshold and the band on order intents; entries and exits exempt
    "G-56",  # that session's volume caps the fill: 200, then 47,505 and 2,295; 50,000 in contrast
    "G-66",  # lot rounding's target gap: 3.33% and one name at 0; 17.5%, five at 0 and E37
)


@pytest.mark.parametrize("case_id", V31_M3A)
def test_cases_v31_M3a_expected_present(case_id: str) -> None:  # noqa: N802 - spec 10.1's name
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The v3.1 metrics cases (T3.Ge, spec 8.2), read by T3.13a, T3.20, T4.6 and T4.12: G-62, G-110,
#: G-125, G-128, G-136 and G-77's (b), the three-session cash-rate case. One case a line.
V31_METRICS = (
    "G-110",  # Calmar 2.001499 from the unrounded CAGR; no drawdown: n/a, ranked below
    "G-125",  # Sortino with no negative return: n/a (no downside); with one, 15.874508
    "G-62",  # the benchmark on the portfolio's dates from inception; excess, TE and IR
    "G-128",  # under one year: the excess and the cost drag over the period, not annualised
    "G-136",  # names sharing an issuer: 0, 2, 3 -> median 2 · max 3 (of 20); nothing blocked
    "G-77b",  # a cash-rate series 0%, 4%, 2%: row t-1's rate, 3,288 won, excess 0.0000000329
)


@pytest.mark.parametrize("case_id", V31_METRICS)
def test_cases_v31_metrics_expected_present(case_id: str) -> None:
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


#: The sizing and risk cases of M3a (T3.Gr, spec 8.2), read by T3.27 to T3.30: G-78 to G-87, a
#: tuple that grows with each pull request of the ticket until it holds all ten. G-95, the
#: hand-calculated sizers, has its own test. One case a line.
SIZING_RISK = (
    "G-78",  # inverse_vol: sigma 0.10, 0.20 -> 2/3, 1/3; the shorthand and the sizer agree
    "G-79",  # ERC with a diagonal covariance: 4/7, 2/7, 1/7, a third of the risk each
    "G-80",  # ERC with a correlated pair: 0.292893 twice and 0.414214; 150 of 252 rows: E43
    "G-81",  # vol_target's k from four terms; the fourth keeps a short sale from being blocked
    "G-82",  # group_caps: a sector of 0.75 cut by 2/3 to 0.166667 a name; <unknown> group counted
    "G-83",  # stop_risk: 1% over 5% = 0.2, capped at 0.1; twelve names scaled to 0.083333
    "G-84",  # drawdown_brake: braked at DD 0.227273, back by the shadow index at DDs 0.090909
    "G-85",  # regime: off 0.3 -> 0.075 a name, cash 0.70; unknown with on_unknown="on": unchanged
    "G-86",  # rule order: group_caps then vol_cap leaves (0.25, 0.25, 0.2); the reverse cuts more
    "G-87",  # risk off = canonical; screen without a ledger: E42; with one, DD 0.227273 -> m 0
)


@pytest.mark.parametrize("case_id", SIZING_RISK)
def test_case_G78_to_G87_expected_present(case_id: str) -> None:  # noqa: N802 - spec 10.1's name
    case, rows = _case(case_id)
    assert case["id"] == case_id
    assert case["expected"], f"{case_id} has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


def test_case_G95_expected_present() -> None:  # noqa: N802 - spec 10.1's name
    """G-95, the hand-calculated sizers: score (rank, raw), vol_parity, equal + cash_floor."""
    case, rows = _case("G-95")
    assert case["id"] == "G-95"
    assert case["expected"], "G-95 has no expected rows"
    assert nan_as_text(rows) == nan_as_text(case["expected"])


def test_nan_as_text_tells_nan_apart() -> None:
    assert nan_as_text([{"v": (1.0, math.nan)}]) == [{"v": [1.0, "NaN"]}]
    assert nan_as_text([math.nan]) != nan_as_text([0.0])


def test_loop_and_engine_rules_catch_a_violation(tmp_path: Path) -> None:
    """The two AST rules refuse what they are for, so a pass above is not vacuous."""
    bad = tmp_path / "bad.py"
    bad.write_text("from nexusbt.accounting import x\nimport nexusbt_tds\ny = [i for i in x]\n")
    assert loops(bad) == ["comprehension"]
    assert engine_imports(bad) == ["nexusbt.accounting", "nexusbt_tds"]
