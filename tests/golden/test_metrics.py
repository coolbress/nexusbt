"""The metric cases against the engine (spec 8.2, 5.7; T3.13c, #919).

Each test compares every row of its case but those it names one by one as left: what another
ticket, or a later pull request of this one, builds. A row it neither computes nor names fails
it.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import warnings
from collections.abc import Collection, Mapping, Sequence
from itertools import accumulate
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

import nexusbt as nx
import nexusbt.contracts as c
from nexusbt.accounting import AccountState
from nexusbt.api._backtest import Series
from nexusbt.api._backtest import series as run_series
from nexusbt.api._run import run_backtest
from nexusbt.api._text import pct
from nexusbt.execution import SimConfig, simulate
from nexusbt.portfolio import build_targets
from nexusbt.research._metrics import ANNUAL, Metrics, Value, excess_rate, metrics, turnover
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.golden

CASES = Path(__file__).parent / "cases"
Key = tuple[str | None, str]  # a row's part and metric


def load(case_id: str) -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load((CASES / f"{case_id}.yaml").read_text(encoding="utf-8"))
    return found


def compare(case: Mapping[str, Any], got: Mapping[Key, object], left: Collection[Key] = ()) -> None:
    """Numbers to the case's 6 places. A `..._wrong` or `..._not_printed` row is a wrong
    rule's number, and `got` holds the engine's, which must differ from it."""
    keys = [(row.get("part"), row["metric"]) for row in case["expected"]]
    assert sorted(map(str, keys)) == sorted(map(str, [*got, *left]))
    for row, key in zip(case["expected"], keys, strict=True):
        if key in left:
            continue
        want = row["value"]
        if key[1].endswith(("_wrong", "_not_printed")):
            assert got[key] != pytest.approx(want, abs=1e-3), key
        elif isinstance(want, float | int | list):
            assert got[key] == pytest.approx(want, abs=5e-7), key
        else:
            assert got[key] == want, key


def shown(figure: Value) -> float | str:
    return f"n/a ({figure.reason})" if figure.value is None else figure.value


def day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def series(rows: Sequence[Mapping[str, Any]], turnovers: Sequence[float] = ()) -> Metrics:
    """A case's `{session, nav}` rows, the NAV in hundredths, at a cash rate of 0."""
    nav = [round(row["nav"] * 100) for row in rows]
    return metrics([day(r["session"]) for r in rows], nav, [0.0] * (len(nav) - 1), turnovers)


def walk(returns: Sequence[float], dates: Sequence[dt.date] = (), nav_0: int = 10**12) -> Metrics:
    """The series that `returns` make from `nav_0`, on consecutive days unless `dates`."""
    nav = list(accumulate(returns, lambda v, r: round(v * (1 + r)), initial=nav_0))
    dates = dates or [dt.date(2024, 1, 1) + dt.timedelta(t) for t in range(len(nav))]
    return metrics(dates, nav, [0.0] * len(returns), [])


def with_deviation(count: int, std: float) -> list[float]:
    """`count` returns of sample standard deviation `std` around a mean of 0.2%, not 0, so
    that a deviation taken from 0 shows: pairs one step above and below it, and the mean
    itself once when `count` is odd."""
    pairs, mean = count // 2, 0.002
    step = std * ((count - 1) / (2 * pairs)) ** 0.5
    return [mean + step, mean - step] * pairs + [mean] * (count % 2)


#: The XKRX sessions from 2020-01-02, G-119 (f)'s "day 1": day 10 is 2020-01-15.
DAYS_OF_F = tuple(dt.date(2020, 1, d) for d in (2, 3, 6, 7, 8, 9, 10, 13, 14, 15, 16, 17, 20, 21))


def a_run(given: Mapping[str, Any], scored: Mapping[dt.date, Mapping[str, float]],
          capital: int) -> Series:  # fmt: skip
    """The series of a run over G-119 (f)'s sessions, two names that open at 100 every day
    and close at 100 to the first decision's session and at 110 after it, so a share bought
    shows in the returns; `scored` each decision's scores."""
    assert (DAYS_OF_F[0], DAYS_OF_F[9]) == (day(given["data_from"]), day(given["first_decision"]))
    opens = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS_OF_F)
    closes = {d: o + dt.timedelta(hours=7) for d, o in zip(DAYS_OF_F, opens, strict=True)}
    rows = [{"market": "KR", "session_date": d, "decision_ts": closes[d], "instrument_id": n,
             "score": s} for d, named in scored.items() for n, s in named.items()]  # fmt: skip
    days = tuple(scored)
    grid = c.DecisionGrid("KR", "XKRX", "KR_close", days[0], days[-1], days,
                          tuple(closes[d] for d in days))  # fmt: skip
    targets, _ = build_targets(c.FactorFrame(pa.Table.from_pylist(rows)), nx.top(2), grid)
    prices = np.full((len(DAYS_OF_F), 2), 100.0)
    closed = prices.copy()
    closed[10:] = 110.0
    view = c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=DAYS_OF_F, ts_open=opens, first=0, instruments=("A", "B"),
        lot=np.ones(2, np.int64), open_price=prices, close_price=closed,
        obs_status=np.zeros((len(DAYS_OF_F), 2), np.int8), halted_full_day=None,
        actions=lambda ts: c.ResolvedActions({}),
    )  # fmt: skip
    start = AccountState.start(2, capital)
    return run_series(simulate(targets, view, SimConfig(), start, None), targets, view)


def test_mdd_includes_inception_nav() -> None:
    """G-61 (a): the first-day loss counts, since NAV_0 is among the peaks. A peak taken from
    the first return would read 0."""
    case = load("G-61")
    got: dict[Key, object] = {
        (part, "max_drawdown"): series(case["input"][part]).max_drawdown.value for part in "ab"
    }
    # the drawdowns' dates, durations and count: not among the six metrics, T3.20's
    durations = {
        "a": "peak_date trough_date drawdown_days recovery_date recovery_days",
        "b": "drawdowns first_peak_date first_trough_date first_drawdown_days"
        " first_recovery_date first_recovery_days second_peak_date second_trough_date"
        " second_drawdown_days second_recovery",
    }
    compare(case, got, left=[(p, m) for p, names in durations.items() for m in names.split()])


def test_G119_thin_metrics() -> None:  # noqa: N802 - plan T3.13c's name
    """G-119, every row. The manifest's record of the 252 in (a) is the saved run's, a later
    pull request of #919."""
    case = load("G-119")
    given = case["input"]
    a = series(given["a"]["nav"])
    vol = given["a"]["volatility"]
    year = walk(with_deviation(vol["sessions"], vol["daily_return_std"])).volatility.value
    got: dict[Key, object] = {
        ("a", "calendar_days"): a.calendar_days,
        ("a", "cagr"): a.cagr.value,
        ("a", "cagr_linear_wrong"): a.cagr.value,
        ("a", "volatility"): year,
        ("a", "volatility_by_sessions_wrong"): year,
        ("a", "annualisation"): ANNUAL,
    }

    flat = walk(given["b"]["returns"])
    got |= {
        ("b", "sharpe"): shown(flat.sharpe),
        ("b", "volatility"): flat.volatility.value,
        ("b", "volatility_label"): flat.label,
        ("b", "max_drawdown"): flat.max_drawdown.value,
        ("b", "total_return"): flat.period_return.value,
        ("b", "cagr"): shown(flat.cagr),
    }

    c = given["c"]

    def at_the_rate(dates: list[dt.date]) -> tuple[Metrics, list[float]]:
        rf = excess_rate(dates, c["cash_rate_bps"], c["day_count"])
        return metrics(dates, [c["nav_minor"]] * len(dates), rf, []), rf

    held, rf = at_the_rate([day(s) for s in c["sessions"]])
    excess = [r - f for r, f in zip(held.returns, rf, strict=True)]
    even, _ = at_the_rate([dt.date(2024, 1, 8) + dt.timedelta(t) for t in range(6)])
    got |= {
        ("c", "excess_returns"): excess,
        ("c", "excess_mean"): sum(excess) / len(excess),
        ("c", "sharpe"): held.sharpe.value,
        ("c", "sharpe_label"): held.label,
        ("c", "sharpe_without_a_weekend"): shown(even.sharpe),
    }

    d = given["d"]
    fell = walk(d["returns"], nav_0=d["nav_0"] * 10**6)  # exact in millionths
    got["d", "max_drawdown"] = fell.max_drawdown.value

    cash_in, two_in_one, drift = given["e"]
    moved = {
        name: weight * (1 + drift["price_change"][name])
        for name, weight in drift["held_at_last_rebalance"].items()
    }
    drifted = {name: weight / sum(moved.values()) for name, weight in moved.items()}
    for name, before, after in (
        ("turnover_cash_into_four", cash_in["before"], cash_in["after"]),
        ("turnover_two_into_one", two_in_one["before"], two_in_one["after"]),
        ("turnover_drift_only", drifted, drift["after"]),
    ):
        names = sorted({*before, *after} - {"cash"})
        was = [before.get(n, 0.0) for n in names]
        now = [after.get(n, 0.0) for n in names]
        got["e", name] = turnover(was, before.get("cash", 0.0), now, after.get("cash", 0.0))

    f = given["f"]
    first = day(f["first_decision"])
    capital = 1_000_000
    bought = a_run(f, {first: {"A": 2.0, "B": 1.0}}, capital)
    assert bought.nav[0] == capital  # NAV_0 is the initial funding, at the first decision
    assert bought.dates[1] == day(f["first_fill_open"])
    # the first decision's scores all NaN, at it and the next two sessions: nothing ordered
    nothing = {d: {"A": math.nan, "B": math.nan} for d in DAYS_OF_F[9:12]}
    waited = a_run(f, nothing | {DAYS_OF_F[12]: {"A": 2.0, "B": 1.0}}, capital)
    found = metrics(bought.dates, bought.nav, [0.0] * (len(bought.nav) - 1), bought.turnovers)
    kept = metrics(waited.dates, waited.nav, [0.0] * (len(waited.nav) - 1), waited.turnovers)
    # bought at 100 at that open and valued at 110 at its close; with no score, nothing was
    assert found.returns[0] == pytest.approx(0.10)
    assert (waited.dates[0], waited.turnovers[:3]) == (first, (0.0, 0.0, 0.0))
    got |= {
        ("f", "nav_0_session"): bought.dates[0].isoformat(),
        ("f", "first_return_session"): bought.dates[1].isoformat(),
        ("f", "cagr_days_counted_from"): found.first.isoformat(),
        ("f", "variant_returns_kept"): list(kept.returns[:3]),
    }
    compare(case, got)


def test_G123_under_one_year_not_annualised() -> None:  # noqa: N802 - plan T3.13c's name
    case = load("G-123")
    a, b = series(case["input"]["a"]), series(case["input"]["b"])
    got: dict[Key, object] = {
        ("a", "calendar_days"): a.calendar_days,
        ("a", "cagr"): shown(a.cagr),
        ("a", "period_return"): a.period_return.value,
        ("a", "period_start"): a.first.isoformat(),
        ("a", "period_end"): a.last.isoformat(),
        ("b", "calendar_days"): b.calendar_days,
        ("b", "cagr"): b.cagr.value,
    }
    compare(case, got, left=[("a", "headline_return")])  # the first screen's line (T3.13d)


def test_G124_under_one_year_label() -> None:  # noqa: N802 - plan T3.13c's name
    """G-124 (a); (b), whose cash earns interest, is T4.19's."""
    case = load("G-124")
    given = case["input"]["a"]
    count, span = given["sessions"], given["calendar_days"]
    first = dt.date(2024, 1, 2)
    dates = [first + dt.timedelta(t) for t in [*range(count), span]]
    got_a = walk(with_deviation(count, given["daily_return_std"]), dates)
    assert (got_a.calendar_days, len(got_a.returns)) == (span, count)
    assert got_a.sharpe.value is not None  # a Sharpe is computed, and carries the label
    got: dict[Key, object] = {
        ("a", "volatility"): got_a.volatility.value,
        ("a", "volatility_label"): got_a.label,
        ("a", "sharpe_label"): got_a.label,
    }
    # (b)'s five session rows name no metric: counted here, and set aside before the compare
    sessions = [r for r in case["expected"] if "metric" not in r]
    assert [(r["part"], r["session"]) for r in sessions] == [
        ("b", f"2024-01-{d}") for d in ("09", "10", "11", "12", "15")
    ]
    rows = [r for r in case["expected"] if "metric" in r]
    summaries = "excess_std epsilon sharpe plain_ratio_not_printed"
    compare(case | {"expected": rows}, got, left=[("b", m) for m in summaries.split()])


def test_G127_turnover_under_one_year() -> None:  # noqa: N802 - plan T3.13c's name
    """G-127: the sum over the period, not stretched to a year. Its three rows of printed
    text are the first screen's (T3.13d); the number the last one forbids is checked here."""
    case = load("G-127")
    given = case["input"]
    dates = [day(given["first_valuation"]), day(given["last_valuation"])]
    run = metrics(dates, [100, 100], [0.0], given["rebalance_turnovers"])
    got: dict[Key, object] = {
        (None, "calendar_days"): run.calendar_days,
        (None, "turnover_sum"): run.turnover.value,
    }
    assert run.turnover.value != pytest.approx(3.0, abs=0.05)  # 1.5 per year of 181 days
    assert run.under_one_year
    left = ["headline_costs_turnover", "details_turnover_per_year", "per_year_form_not_printed"]
    compare(case, got, left=[(None, metric) for metric in left])


def test_G131_one_return_or_one_date() -> None:  # noqa: N802 - plan T3.13c's name
    case = load("G-131")
    got: dict[Key, object] = {}
    for part in ("a", "b"):
        found = series(case["input"][part])  # nothing divides by zero
        got |= {
            (part, "returns"): len(found.returns),
            (part, "volatility"): shown(found.volatility),
            (part, "sharpe"): shown(found.sharpe),
            (part, "cagr"): shown(found.cagr),
            (part, "period_return"): found.period_return.value,
        }
    assert series(case["input"]["b"]).period_return.reason == "one valuation date"
    compare(case, got, left=[("a", "sortino"), ("b", "sortino")])  # Sortino is T3.13a's


def test_G137_small_values() -> None:  # noqa: N802 - plan T3.13d's name
    case = load("G-137")
    for row, given in zip(case["expected"], case["input"]["total_returns"], strict=True):
        assert row["stored"] == given  # the stored value is the unrounded number
        assert pct(given) == row["printed"]


def test_G135_delisted_in_period_always_shown(  # noqa: N802 - plan T3.13d's name
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G-135: d and u of the run, in its manifest (`data.delisted_in_period`), and the first
    screen's `data` line that says them, zero included. The case's 412 names cannot be made by
    the generator with none delisted at random, so the rule is run on the `tiny` package (6 KR
    names, no `delistings` row, no `delisted_on`): (b) it records 0 of 6, the zero shown all
    the same; (a) with two names given a `delistings` row inside the period it records 2 of 6,
    and one outside it, none."""
    case = load("G-135")
    assert (case["expected"][0]["d"], case["expected"][1]["d"]) == (7, 0)  # the case's own rule
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    family = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
    (tmp_path / "nexusbt.toml").write_text(family, encoding="utf-8")

    def backtest(name: str, events: Sequence[Mapping[str, Any]] = ()) -> Any:
        root = make_snapshot(tmp_path / name, preset="tiny", markets=("KR",), events=events)
        strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                               rebalance=nx.daily(), portfolio=nx.top(1))  # fmt: skip
        given = {"defaults": {"start": "2020-01-02", "end": "2020-03-31"},
                 "data": {"path": str(root)}}  # fmt: skip
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return run_backtest(strategy, given, {})

    def counted(run: Any) -> Any:
        return run.manifest["data"]["delisted_in_period"]

    def said(run: Any) -> str:
        """What the headline's `data` line says of it (3.9 rule 11)."""
        line = next(x for x in str(run).splitlines() if x.startswith("data "))
        return re.search(r"delisted .*? in the period", line).group()  # type: ignore[union-attr]

    plain = backtest("b")
    assert counted(plain) == {"delisted": 0, "universe": 6}
    assert said(plain) == "delisted 0 of 6 in the period"  # the zero is shown all the same
    held = set(pq.read_table(plain.path / "targets.parquet")["instrument_id"].to_pylist())
    spare = [f"KR:T{n:05d}" for n in range(1, 7) if f"KR:T{n:05d}" not in held]
    assert len(spare) >= 3  # names the top-1 strategy never holds: a delisting cannot touch it

    def exits(names: Sequence[str], day: dt.date) -> list[Mapping[str, Any]]:
        return [{"dataset": "delistings", "instrument_id": i, "exit_date": day} for i in names]

    inside = backtest("a", exits(spare[:2], dt.date(2020, 2, 10)))
    assert counted(inside) == {"delisted": 2, "universe": 6}
    assert said(inside) == "delisted 2 of 6 in the period"
    after = backtest("c", exits(spare[:1], dt.date(2020, 3, 31)))  # the period's last session
    assert counted(after) == {"delisted": 1, "universe": 6}  # the day itself is in the period
    short = {"defaults": {"start": "2020-01-02", "end": "2020-01-31"}}
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(1))  # fmt: skip
    root = make_snapshot(tmp_path / "d", preset="tiny", markets=("KR",),
                         events=exits(spare[:2], dt.date(2020, 2, 10)))  # fmt: skip
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        early = run_backtest(strategy, short | {"data": {"path": str(root)}}, {})
    assert counted(early)["delisted"] == 0  # delisted after this run's period
