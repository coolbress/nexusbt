"""What a backtest records (T3.13c, #919). The decisions named are #919's."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from nexusbt.api import _record
from nexusbt.api._headline import fill_cap_said, withholding_said
from nexusbt.api._knobs import loop_knobs
from nexusbt.artifacts import RunStore
from nexusbt.config import Config, _load_layers
from nexusbt.config._places import Place
from nexusbt.contracts import ConfigError
from nexusbt.execution import SimConfig
from nexusbt.research._metrics import Metrics, metrics

pytestmark = pytest.mark.unit

DAYS = [dt.date(2024, 1, d) for d in (8, 9, 10, 11, 12, 15)]


def test_run_warnings_one_line_per_open_code_then_each_e30() -> None:
    """3.9, 6.6 (c), #920 decision 7: `data.warnings` keeps the open's count per code and adds
    `E30` once for each E30 the run said; the manifest's list has a line `{code} x{count}`
    (x the multiplication sign) for each open code in code order, then the E30 lines; no
    warning at all, no entry."""
    counts, lines = _record.run_warnings({"V002": 1, "A010": 2}, ["E30 first", "E30 second"])
    assert counts == {"V002": 1, "A010": 2, "E30": 2}
    times = chr(215)
    assert lines == [f"A010 {times}2", f"V002 {times}1", "E30 first", "E30 second"]
    assert _record.run_warnings({}, []) == ({}, [])


def flat() -> Metrics:
    """G-119 (b): 5 sessions at the same NAV, one rebalance from cash into the names."""
    return metrics(DAYS, [1_000_000] * 6, [0.0] * 5, [1.0])


def configured(tmp_path: Path, text: str = "", **asked: Any) -> Config:
    (path := tmp_path / "nexusbt.toml").write_text(text, encoding="utf-8")
    run = [(Place.BACKTEST, asked)] if asked else []
    return _load_layers(path, run=run, markets={"KR": "KRW", "US": "USD"})


def test_metrics_json_writes_each_metric_with_its_status() -> None:
    """#919 Decisions, 16 and 18: the file as a person reads it."""
    got = _record.metrics_document(flat(), ["no fill cap"])
    short = "under one year: 5 sessions"
    assert got == {
        "metrics": {
            "period_return": {"value": 0.0, "status": None},
            "cagr": {"value": None, "status": "under one year"},
            "volatility": {"value": 0.0, "status": None, "label": short},
            "sharpe": {"value": None, "status": "zero variance", "label": short},
            "sharpe_se": {"value": None, "status": "T < 30"},
            "max_drawdown": {"value": 0.0, "status": None},
            "turnover": {"value": 1.0, "status": None, "label": "over the period"},
        },
        "evaluation_context": {
            "method": "linear", "primary": "metrics", "reference": None,
            "primary_period": ["2024-01-08", "2024-01-15"], "reference_period": None,
            "exposure": None, "comparison_set": None, "is_scores": None,
        },
        "diagnostics": [],
        "provenance": {
            "exposure": None, "preregistration": None, "approximations": None,
            "assumptions": ["no fill cap"],
        },
    }  # fmt: skip
    year = metrics([DAYS[0], dt.date(2025, 1, 8)], [100, 110], [0.0], [1.0])
    over = _record.metrics_document(year, [])["metrics"]
    assert "label" not in over["turnover"] | over["volatility"]


def test_the_end_of_the_run_writes_a_pay_day_as_its_date() -> None:
    """#919 Decisions, 17: session 1 is the calendar's second day; session 6, one past its
    last, has no date."""
    rows = [{"instrument_id": "X", "amount_minor": 5_000, "pay_session": 1},
            {"instrument_id": "Y", "amount_minor": -300, "pay_session": 6}]  # fmt: skip
    waiting = [{"instrument_id": "Y", "qty": 100, "amount_minor": None}]
    done: Any = SimpleNamespace(
        final_open_orders=[], unpaid_receivables=rows, pending_entitlements=waiting
    )
    assert _record.end_of_run(done, DAYS) == {
        "final_open_orders": [],
        "unpaid_receivables": [
            {"instrument_id": "X", "amount_minor": 5_000, "pay_date": "2024-01-09"},
            {"instrument_id": "Y", "amount_minor": -300, "pay_date": None},
        ],
        "pending_entitlements": waiting,
    }  # fmt: skip


def test_run_metrics_is_one_row_a_metric() -> None:
    table = _record.metric_table(flat(), valued=6)
    assert table.column_names == [
        "role", "method", "series", "period_first", "period_last", "metric", "value",
        "status", "n_valid", "n_total", "comparison_set",
    ]  # fmt: skip
    rows = {r["metric"]: r for r in table.to_pylist()}
    assert tuple(rows) == _record.NAMES
    assert rows["cagr"] == {
        "role": "primary", "method": "linear", "series": "linear",
        "period_first": DAYS[0], "period_last": DAYS[-1], "metric": "cagr",
        "value": None, "status": "under one year", "n_valid": 5, "n_total": 5,
        "comparison_set": None,
    }  # fmt: skip
    # 25: a session without a return counts in the total alone
    holed = metrics(DAYS[:4], [100, 0, 0, 0], [0.0] * 3, [])
    first = _record.metric_table(holed, valued=4).to_pylist()[0]
    assert (first["n_valid"], first["n_total"]) == (1, 3)


def test_sim_config_holds_every_knob_with_the_settings_rate_and_tie_break(
    tmp_path: Path,
) -> None:
    plain = _record.sim_config(SimConfig(), configured(tmp_path), "KR")
    assert set(plain) == set(SimConfig.__dataclass_fields__)
    assert (plain["tiebreak"], plain["cash_rate_bps"]) == ("hash", 0)
    assert (plain["order_type"], plain["cost_sensitivity"]) == ("market", [0, 1, 2])
    text = '[portfolio]\ntiebreak = "id"\n[account]\ncash_rate_bps = {KR = 365, US = 5}\n'
    set_ = _record.sim_config(SimConfig(), configured(tmp_path, text), "KR")
    assert (set_["tiebreak"], set_["cash_rate_bps"]) == ("id", 365)


@pytest.mark.parametrize(
    ("ratio", "written"),
    [("literal", {"decimal_ratio": "literal"}), ("exclude_instrument", None),
     ("require_exact", None)],
)  # fmt: skip
def test_a_literal_decimal_ratio_is_recorded_in_the_policies(
    tmp_path: Path, ratio: str, written: object
) -> None:
    """#919 Decisions, 32; 3.11: "literal is recorded in the manifest
    `policies.corporate_actions`"."""
    config = configured(tmp_path, f'[corporate_actions]\ndecimal_ratio = "{ratio}"\n')
    sim = _record.sim_config(loop_knobs(config, "KR"), config, "KR")
    got = _record.manifest_fields(config, sim, "KR", {}, None)
    assert got["policies"]["corporate_actions"] == written


@pytest.mark.parametrize("table", ["/home/someone/private/costs.csv", "my-table"])
def test_no_field_of_the_manifest_shows_a_path(tmp_path: Path, table: str) -> None:
    """A knob's or a parameter's value is masked as `config` masks it (#919 Decisions, 11
    and 15): the table of a path key whatever its shape."""
    text = f'[costs]\nprofile = "none"\nbps_table = "{table}"\n'
    config = configured(tmp_path, text)
    sim = _record.sim_config(SimConfig(bps_table=table), config, "KR")
    assert sim["bps_table"] == "<local path>"
    got = _record.manifest_fields(config, sim, "KR", {"file": "~/mine.csv", "n": 3}, None)
    assert got["params"] == {"file": "<local path>", "n": 3}
    written = json.dumps(got)
    assert table not in written
    assert "mine.csv" not in written
    # a parameter's name shaped like a path: the table goes whole, as in `config` (15)
    named = _record.manifest_fields(config, sim, "KR", {"~me/n.csv": 20, "n": 3}, None)
    assert named["params"] == "<local path>"
    numbers = {"n": np.int64(20), "w": [np.float32(0.5)]}
    whole = _record.manifest_fields(config, sim, "KR", numbers, None)
    assert whole["params"] == {"n": 20, "w": [0.5]}  # numbers, not their repr
    # a tuple is read as the list JSON writes, its strings and its names
    tupled = _record.manifest_fields(config, sim, "KR", {"p": ("~/mine.csv", 1)}, None)
    assert tupled["params"] == {"p": ["<local path>", 1]}
    nested = _record.manifest_fields(config, sim, "KR", {"p": ({"/srv/x": 1},)}, None)
    assert nested["params"] == "<local path>"
    # what the masking cannot read is not recorded
    for unread in (PurePosixPath("/srv/x"), {"/srv/x"}, b"/srv/x", np.datetime64("2024-01-02")):
        with pytest.raises(TypeError, match="cannot be recorded"):
            _record.manifest_fields(config, sim, "KR", {"p": unread}, None)


def test_the_datas_policy_names_and_lines_are_masked_where_they_are_paths(
    tmp_path: Path,
) -> None:
    """#919 Decisions, 33: the rule of 13 and 15 over what the data wrote."""
    config = configured(tmp_path)
    sim = _record.sim_config(SimConfig(), config, "KR")

    def snapshot(given: dict[str, Any]) -> Any:
        return _record.manifest_fields(config, sim, "KR", {}, given)["policies"]["snapshot"]

    given = {"delisting": "exit-value-v1", "adjustment": "/mnt/me/x", "files": ["a.csv", "v1"]}
    assert snapshot(given) == {
        "delisting": "exit-value-v1", "adjustment": "<local path>",
        "files": ["<local path>", "v1"],
    }  # fmt: skip
    assert snapshot({"/home/me/policy": "v1"}) == "<local path>"  # a name: the whole (15)
    kept = [
        "lot 1 from the KR pack (6 instruments)",
        "fallback F-16 used: volume unit unverified (TDS-V011), no repair for KR",
        "calendar KR inferred from bar dates (3 sessions, 2020-01-02..2020-01-06): not "
        "compared with an exchange calendar; a day with no bar for any instrument cannot be seen",
    ]
    held = ["opened /home/me/snap", "read (~me) as given", "from prices.CSV.", r"at C:\me",
            "see `prices.csv`!", "dir {~me}", "file <a.parquet>", "file “a.csv”",
            "owner=~me", "home is .parquet", "copied to ~", "root (~) here", ".~me", "_~me_",
            "see __prices.csv__", "a.csv;next", "prices.csv's rows", "file:~me"]  # fmt: skip
    said = _record.assumptions(sim, [*kept, *held], market="KR")
    assert said[-len(kept) - len(held) :] == [*kept, *["<local path>"] * len(held)]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), [1.0, float("-inf")]])
def test_a_number_json_cannot_hold_is_refused_before_the_run(tmp_path: Path, value: object) -> None:
    """The note from #998: by its name, not by JSON's message after the run."""
    config = configured(tmp_path)
    sim = _record.sim_config(SimConfig(), config, "KR")
    with pytest.raises(ConfigError, match=r"params: edge = .*not made of finite numbers"):
        _record.manifest_fields(config, sim, "KR", {"edge": value, "n": 1}, None)
    broken = sim | {"cost_sensitivity": [1, value]}
    with pytest.raises(ConfigError, match="the knob cost_sensitivity = "):
        _record.manifest_fields(config, broken, "KR", {}, None)
    with pytest.raises(ConfigError, match=r"the data's policy edge = "):
        _record.manifest_fields(config, sim, "KR", {}, {"edge": value})
    # the settings refuse theirs as they are read
    with pytest.raises(ConfigError, match="not a number"):
        configured(tmp_path, "[gates]\nic_t = nan\n")


def test_two_parameter_names_written_alike_are_refused(tmp_path: Path) -> None:
    config = configured(tmp_path)
    sim = _record.sim_config(SimConfig(), config, "KR")
    two: dict[Any, int] = {1: 10, "1": 20}
    deep: dict[str, Any] = {"w": [{None: float("nan"), "null": 2}]}  # also hides a NaN
    for params, name in ((two, "'1'"), ({"w": two}, "'1'"), (deep, "'null'")):
        with pytest.raises(ConfigError, match=f"two names are written alike, {name}"):
            _record.manifest_fields(config, sim, "KR", params, None)


#: The costs' sentence of a run of the profile `none` with no verified statutory row.
NO_ROW = "own costs not set · statutory charges not booked (no verified row)"


def test_assumptions_are_the_lines_true_of_the_run() -> None:
    """#919 Decisions, 19. The fill cap's is 5.6.6's sentence where the default cap or the
    preset's same-bar cap acts (#1087 Decisions, 2; #1171 Decisions, 1), and `no fill cap`
    where none does."""
    always = [
        "immediate settlement research model",
        "intraday sale proceeds usable from close phase",
        "longs fully cash-funded; no margin loan",
    ]
    untaxed = {"withholding": None, "cash_rate_bps": 0, "capacity_basis": "lagged_adv"}
    assert _record.assumptions(untaxed, ["lot line"], market="KR") == [
        *always, "dividends pre-withholding",
        "fill quantity capped by realized session volume (ex-post bound); full-session volume"
        " used for open fills", NO_ROW, "lot line",
    ]  # fmt: skip
    same_bar = {"withholding": 0.1, "cash_rate_bps": 365.0, "capacity_basis": "same_bar_volume"}
    rated = _record.assumptions(same_bar, [], market="US")
    assert rated == [
        *always, "dividends after withholding (US 10%)",
        "fill quantity capped by realized session volume (ex-post bound); full-session volume"
        " used for open fills", NO_ROW,
        "cash interest not booked; cash_rate_bps 365 is the Sharpe's rf only",
    ]  # fmt: skip
    uncapped = _record.assumptions(untaxed | {"capacity_basis": "none"}, [], market="KR")
    assert "no fill cap" in uncapped


def test_the_prior_mode_says_it_ran() -> None:
    """5.6.6 and 3.9 (#1154): under `volume_cap = "prior"` the manifest's sentence is "fill
    quantity capped by past volume only", and the first screen's and the details' form names
    the mode; under the default, the session forms stay."""
    prior = {"withholding": None, "cash_rate_bps": 0, "capacity_basis": "lagged_adv",
             "volume_cap": "prior"}  # fmt: skip
    said = _record.assumptions(prior, [], market="KR")
    assert "fill quantity capped by past volume only" in said
    assert not [s for s in said if "realized session volume" in s]
    assert fill_cap_said(prior, short=True) == (
        'fill qty capped by past volume only (volume_cap = "prior")'
    )
    session = prior | {"volume_cap": "session"}
    assert fill_cap_said(session, short=True) == (
        "fill qty capped by realized session volume (ex-post)"
    )


def test_a_market_without_price_limits_says_so() -> None:
    """3.9 (5), #1086 Decisions 3 and 7: a market whose rules pack has no `price_limits` says
    so among the assumptions, with US's bands and breakers named; one with limits says
    nothing of them."""
    sim = {"withholding": None, "cash_rate_bps": 0, "capacity_basis": "lagged_adv"}
    found = {m: [s for s in _record.assumptions(sim, [], market=m, limits=m == "KR")
                 if s.startswith("price limits")] for m in ("US", "JP", "KR")}  # fmt: skip
    assert found == {
        "US": ["price limits not modelled (US: none in rules pack; LULD bands and circuit"
               " breakers not simulated)"],
        "JP": ["price limits not modelled (JP: none in rules pack)"],
        "KR": [],
    }  # fmt: skip


@pytest.mark.parametrize(
    ("rates", "said"),
    [({"KR": 0.0, "US": None}, "dividends pre-withholding"),
     ({"KR": 0.154}, "dividends after withholding (KR 15.4%)"),
     ({"US": 0.15, "KR": 0.154}, "dividends after withholding (KR 15.4%, US 15%)"),
     ({"US": 0.15, "KR": 0.0}, "dividends after withholding (US 15%)"),
     ({"KR": 0.12345678}, "dividends after withholding (KR 12.345678%)")],
)  # fmt: skip
def test_the_withholding_sentence(rates: dict[str, Any], said: str) -> None:
    """#1083 Decision 7: 0 in every market is 5.6.11's sentence; otherwise each market whose
    rate is not 0, in the order of the codes, its rate a percentage as written."""
    assert withholding_said(rates) == said


def test_the_manifests_fields(tmp_path: Path) -> None:
    config = configured(tmp_path, defaults={"capital": 5_000_000})
    sim = _record.sim_config(SimConfig(), config, "US")
    given = {"delisting": "exit-value-v1", "adjustment": "adj-forward-cum-v1"}
    got = _record.manifest_fields(config, sim, "US", {"n": 20}, given)
    assert got["policies"] == {  # Decision 30's example
        "fill_model": "daily-ohlc-adverse-v1", "settlement": "immediate", "cost_model": None,
        "cost_table_sha256": None, "delisting": None, "dividends": None,
        "corporate_actions": None, "snapshot": given,
    }  # fmt: skip
    assert _record.manifest_fields(config, sim, "US", {}, None)["policies"]["snapshot"] == {}
    # one market: its sleeve holds all the capital, whatever `[defaults] universe` names
    assert config.resolved["sleeves"] == {"KR": 0.5, "US": 0.5}
    assert got["sleeves"] == got["resolved_defaults"]["sleeves"] == {"US": 1.0}
    assert (got["clock"], got["segment"], got["annualisation"]) == ("KR_close", "train", 252)
    assert (got["params"], got["sim_config"]) == ({"n": 20}, sim)
    assert got["scenarios"] == {"run": False, "waits_for": "T3.13b"}
    assert got["config"]["defaults.capital"] == {"value": 5_000_000, "place": "backtest()"}
    for unmade in ("segments_touched", "candidate_key", "observation_id", "cohort_sha256",
                   "study_id", "trial_counts"):  # fmt: skip
        assert got[unmade] is None
    assert "decision_contexts_hash" not in got  # the run's own, with its table (#1036)
    assert "validation" not in got  # 5.9.2: only beside a method other than linear
    assert '"none"' not in json.dumps({k: v for k, v in got.items() if k != "sim_config"
                                       and k != "config"})  # fmt: skip


def test_write_json_is_an_output_of_the_run_and_takes_no_nan(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs")
    txn = store.begin("backtest", "mom", None)
    with pytest.raises(ValueError, match="not JSON compliant"):
        txn.write_json("metrics", {"value": float("nan")})
    txn.write_json("metrics", _record.metrics_document(flat(), []))
    folder = txn.seal().path
    text = (folder / "metrics.json").read_text(encoding="utf-8")
    assert json.loads(text)["metrics"]["turnover"]["label"] == "over the period"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest["outputs"]) == ["metrics.json"]
