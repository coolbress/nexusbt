"""The developer examples under `examples/dev/` run and print what their ticket says (10.1)."""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.examples

ROOT = Path(__file__).resolve().parents[2]
#: The last KRX session of each month of 2019 (the exchange is closed on 12-31).
MONTH_ENDS_2019 = (
    "2019-01-31", "2019-02-28", "2019-03-29", "2019-04-30", "2019-05-31", "2019-06-28",
    "2019-07-31", "2019-08-30", "2019-09-30", "2019-10-31", "2019-11-29", "2019-12-30",
)  # fmt: skip


def test_show_grid_prints_the_month_ends_of_2019() -> None:
    """T1.3's "Done means" (#235): 12 month-end sessions with `decision_ts` in UTC, an E9
    notice for a start date on a holiday, and `every(5)` unmoved by a start one day later."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_grid.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    assert lines[2:14] == [f"{day}  {day}T06:30:00Z" for day in MONTH_ENDS_2019]
    assert lines[14] == "12 month-end sessions"
    e9 = "notice: SessionNotice [E9] start - start 2019-01-01 is not a KR session; using 2019-01-02"
    assert e9 in lines
    every = [line.split(": ")[1] for line in lines if line.startswith("every(5) from")]
    assert every == ["2019-01-03, 2019-01-10, 2019-01-17, 2019-01-24, 2019-01-31"] * 2
    assert lines[-1].endswith("True")


def test_show_ties_prints_both_tiebreak_orders_and_equal_zscore_bits() -> None:
    """T1.11's "Done means" (#244): three equal scores ranked 1, 2, 3 in `instrument_id` order
    with `tiebreak="id"` and in T-27's order with the default hash; `zscore` the same bits
    under a shuffled memory order."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_ties.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    t27 = yaml.safe_load((ROOT / "tests" / "golden" / "cases" / "T-27.yaml").read_text())
    for policy, column in (("id", "id_order"), ("hash", "hash_order")):
        ranked = sorted(t27["expected"], key=lambda row: row["instrument_id"])
        cells = "  ".join(f"{row['instrument_id']} {row[column]}" for row in ranked)
        assert f'rank(method="ordinal"), tiebreak="{policy}":  {cells}' in lines
    held = lines[-4].removeprefix("left fold in memory order: in id order ").split(", shuffled ")
    assert held[0] != held[1]  # the data is one whose sum the memory order moves
    in_id_order, shuffled = (line.split()[-1] for line in lines[-3:-1])
    assert lines[-3].startswith("zscore sha256, columns in instrument_id order:")
    assert lines[-2].startswith("zscore sha256, columns shuffled:")
    assert in_id_order == shuffled
    assert lines[-1] == "zscore bit-identical under the shuffle: True"


def test_show_targets_prints_one_decision_with_a_sum_of_at_most_one() -> None:
    """T3.1a's "Done means" (#908): the TargetFrame of one decision, selection rank and weight,
    with a sum of at most 1; and three names at 1/3 when `top(4)` finds three scores."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_targets.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    assert [line.split()[1:] for line in lines[2:5]] == [
        ["KR:T00004", "5.0", "1", "0.333333"], ["KR:T00006", "4.0", "2", "0.333333"],
        ["KR:T00002", "2.0", "3", "0.333333"],
    ]  # fmt: skip
    assert lines[5] == "sum of weights 1.000000, n_tied_at_cutoff 3"
    assert [line.split()[1::3] for line in lines[9:12]] == [
        ["KR:T00003", "0.333333"], ["KR:T00005", "0.333333"], ["KR:T00001", "0.333333"],
    ]  # fmt: skip
    assert lines[12] == "sum of weights 1.000000, n_tied_at_cutoff 0"


def test_show_strategy_prints_its_decision_dates_monthly_and_daily() -> None:
    """T3.2a's "Done means" (#909): a one-factor strategy prints its decision dates over one
    year, the 12 month-end sessions of `monthly()` and every session of `daily()`."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_strategy.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    assert lines[0] == "strategy show_strategy: params N = 10"
    assert lines[3] == "monthly(): 12 decisions in 2019"
    assert " ".join(lines[4:6]).split() == list(MONTH_ENDS_2019)
    assert lines[7] == "daily(): 246 decisions in 2019"
    days = [f"{line.split(':')[0].strip()}-{day}" for line in lines[8:20]
            for day in line.split(": ")[1].split()]  # fmt: skip
    assert (len(days), days[0], days[-1]) == (246, "2019-01-02", "2019-12-30")
    assert set(MONTH_ENDS_2019) <= set(days)


def test_show_terminal_value_prints_each_policy_of_the_table() -> None:
    """T2.7a's "Done means" (#907): for a held delisting of synthetic small, the amount,
    `ts_known` and basis under each policy of 5.6.13's table: an observed one the same under
    the first four, an estimated one `ret_policy`, 0, `ret_lo` and `ret_hi` of its reference
    price, and the preset's `last_price` 0 for both."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_terminal_value.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    blocks = [block.splitlines() for block in done.stdout.strip().split("\n\n")]
    assert [block[0].split()[1] for block in blocks] == ["observed", "estimated", "unobserved"]
    policies = ["observed_then_policy", "observed_only", "lo", "hi", "last_price"]
    for block in blocks:
        assert [line.split()[0] for line in block[1:]] == policies
        assert all("ts_known 2019-" in line for line in block[1:])
    observed, estimated = ([line.split() for line in block[1:]] for block in blocks[:2])
    assert {(cells[2], cells[-1]) for cells in observed[:4]} == {
        ("100980880.00", "observed_exclusive")
    }
    # the preset's `last_price` reads no observed return: 100 x 800800 (#924 Decisions, 2)
    assert (observed[4][2], observed[4][-1]) == ("80080000.00", "policy")
    amounts = ["10222605.00", "19350000.00", "0.00", "19350000.00", "19350000.00"]  # 100 x 193500
    assert [cells[2] for cells in estimated] == amounts
    assert {cells[-1] for cells in estimated} == {"policy"}


def test_show_universe_prints_its_size_beside_the_listed_count() -> None:
    """T2.4a's "Done means" (#906): per session the size of `nx.universe("KR")` beside the
    listed count, the same number on every session; a market the snapshot lacks is E16."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_universe.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    assert lines[0].split() == ["session", "universe", "listed"]
    rows = [line.split() for line in lines[1 : lines.index("") - 1]]
    assert rows[0] == ["2019-01-02", "31", "31"]
    assert len(rows) > 1  # the count changes: listings and delistings in the year
    assert all(row[1] == row[2] for row in rows)
    assert lines[lines.index("") - 1] == "246 sessions; universe = listed on every one: True"
    assert lines[lines.index("") + 1] == "ConfigError [E16]"
    assert "  what   universe: unknown market 'JP'; snapshot markets: KR, US" in lines


def test_m1_screen_prints_the_top_10_per_market_and_the_run(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1.13's "Done means" (#249): the top 10 momentum per market on each market's last
    session of the synthetic `small` package, ranks 1 to 10 in each, and the run id. Run as
    `__main__` in this process; `monkeypatch` gives the example's `chdir` back."""
    monkeypatch.chdir(Path.cwd())
    runpy.run_path(str(ROOT / "examples" / "m1_screen.py"), run_name="__main__")
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("factor  screen as of KR 2019-12-30 close · US 2019-12-31 close")
    rows = [line.split() for line in lines[2:22]]
    assert [(r[0], r[2]) for r in rows] == [(str(n), m) for m in ("KR", "US") for n in range(1, 11)]
    assert lines[22] == "universe: default"
    assert "selected 10/" in lines[23]
    run_id = lines[23].rsplit(" run ", 1)[1]
    assert run_id.split("-")[2:4] == ["screen", "m1_screen"]
    assert lines[24].endswith(f"/runs/{run_id}")


def test_show_adjustment_prints_the_golden_windows() -> None:
    """T1.8's "Done means" (#241): the T-07 windows across a split and a reverse split, NaN
    before a null `price_factor` with the `AdjustmentUnavailable` count of T-15, and an
    amended split ratio giving another window at a later reference time."""
    command = [sys.executable, str(ROOT / "examples" / "dev" / "show_adjustment.py")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    lines = done.stdout.splitlines()
    cases = ROOT / "tests" / "golden" / "cases"
    t07 = yaml.safe_load((cases / "T-07.yaml").read_text())["expected"]
    for row in (r for r in t07 if r["window"] == 3):
        cells = [float(x) for x in row["adjusted_window"]]
        assert f"{row['session']}  window {cells}  mean {row['sma']}" in lines
    for row in yaml.safe_load((cases / "T-15.yaml").read_text())["expected"]:
        cells = [float(x) for x in row["adjusted_window"]]
        assert (f"{row['session']}  window {cells}  nanmean {row['sma3']}"
                f"  AdjustmentUnavailable {row['adjustment_unavailable']}") in lines  # fmt: skip
    assert lines[-3:] == [
        "window of 2020-01-08 known at 2019-12-01: [104.0, 53.0, 54.0]",  # as traded
        "window of 2020-01-08 known at 2019-12-31: [52.0, 53.0, 54.0]",  # 2 for 1
        "window of 2020-01-08 known at 2020-01-09: [26.0, 53.0, 54.0]",  # amended: 4 for 1
    ]
