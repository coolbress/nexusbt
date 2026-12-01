"""The loop's knobs from the settings (T3.13c, #919)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from nexusbt.api._knobs import KNOBS, loop_knobs
from nexusbt.config import DEFAULTS, PACK, SCHEMA, Config, Each, _load_layers
from nexusbt.config._places import Place, plain
from nexusbt.contracts import CapabilityError
from nexusbt.execution import SimConfig
from nexusbt.execution._knobs import refuse_unapplied

pytestmark = pytest.mark.unit

KR = {"KR": "KRW"}


def configured(
    tmp_path: Path, text: str = "", asked: Mapping[str, Any] | None = None, **more: Any
) -> Config:
    (path := tmp_path / "nexusbt.toml").write_text(text, encoding="utf-8")
    run = [(Place.BACKTEST, asked or {})]
    return _load_layers(path, run=run, markets=more.pop("markets", KR), **more)


def test_knobs_are_the_settings_a_place_gave(tmp_path: Path) -> None:
    plain_run = loop_knobs(configured(tmp_path), "KR")
    assert plain_run == SimConfig()  # nothing given: every default, so no E18
    text = (
        '[execution]\nat = "close"\nrebalance_band = 0.1\nmax_order_age_sessions = 5\n'
        '[costs]\nprofile = "none"\nsensitivity = [0, 1]\n[dividends]\nwithholding = {KR = 0.1}\n'
        "[account]\ncash_rate_bps = 365\n"
    )
    got = loop_knobs(configured(tmp_path, text), "KR")
    assert (got.at, got.rebalance_band, got.max_age_sessions) == ("close", 0.1, 5)
    assert (got.cost_profile, got.cost_sensitivity, got.withholding) == ("none", (0, 1), 0.1)
    assert got.cash_rate_bps == 0.0  # the Sharpe's rf_t alone: M1b books no interest
    with pytest.raises(CapabilityError, match=r"rebalance_band=0\.1"):
        refuse_unapplied(got)  # the loop's E18 names what a person set
    two = {"KR": "KRW", "US": "USD"}
    other = configured(tmp_path, "[dividends]\nwithholding = {US = 0.3}\n", markets=two)
    assert loop_knobs(other, "US").withholding == 0.3
    assert loop_knobs(other, "KR") == SimConfig()  # a table with no cell for the market
    by_id = loop_knobs(configured(tmp_path, '[portfolio]\ntiebreak = "id"\n'), "KR")
    refuse_unapplied(by_id)  # the targets' tie-break (#908), nothing the loop refuses
    rounded = '[rounding.KR]\ndividend_withholding = {mode = "down", unit = 10}\n'
    got = loop_knobs(configured(tmp_path, rounded), "KR")
    with pytest.raises(CapabilityError, match="money_rounding_rules="):
        refuse_unapplied(got)  # not dropped: the loop rounds half up
    # a closer place replaces the market's whole table; what it leaves is refused too, so
    # no table that named a rounding runs, not even an empty one or one that asks for half up
    nearer = {"cash_in_lieu": {"mode": "half_up", "unit": 1}}
    for table in (nearer, {}):
        over = configured(tmp_path, rounded, asked={"rounding": {"KR": table}})
        with pytest.raises(CapabilityError, match="money_rounding_rules="):
            refuse_unapplied(loop_knobs(over, "KR"))
    assert loop_knobs(configured(tmp_path, rounded, markets=two), "US") == SimConfig()


def test_a_default_written_out_is_refused_by_nothing(tmp_path: Path) -> None:
    """3.11's default of each knob, given by a person, is the loop's own: a template that
    writes the defaults out runs. Margin's keys need `type = "margin"`."""
    margin = {"account.initial_margin", "account.maintenance_margin", "account.debit_rate_bps"}
    asked: dict[str, dict[str, Any]] = {}
    for key in KNOBS:
        table, name = key.split(".")
        default = DEFAULTS[table][name]
        if key in margin or default is None or default is PACK:
            continue
        by_market = isinstance(default, Each)  # "the same in every market": a table
        asked.setdefault(table, {})[name] = {"KR": default.value} if by_market else plain(default)
    assert sum(map(len, asked.values())) > 20
    knobs = loop_knobs(configured(tmp_path, asked=asked), "KR")
    refuse_unapplied(knobs)


def test_every_key_of_the_knobs_tables_is_mapped_or_named() -> None:
    """A setting added to these tables later cannot be read by no one in silence."""
    tables = ("execution", "costs", "corporate_actions", "delisting", "dividends", "shorting",
              "account", "taxes")  # fmt: skip
    keys = {f"{t}.{k}" for t in tables for k in SCHEMA[t]}
    left = {
        "execution.intraday_proceeds",  # reserved: one value
        "costs.table",  # a cost table's file: read with the costs (T3.8)
        "account.cash_rate_bps", "account.cash_rate",  # rf_t; a series is E18
        "delisting.scenarios",  # the scenarios' switch, not the loop's
        "taxes.currency", "taxes.pay", "taxes.pay_month", "taxes.groups",  # with a profile
    }  # fmt: skip
    assert keys == set(KNOBS) - {"portfolio.band_entries"} | left
    assert set(KNOBS.values()) <= set(SimConfig.__dataclass_fields__)


def test_a_cash_rate_series_and_the_zipline_preset_stop(tmp_path: Path) -> None:
    series = configured(tmp_path, '[account]\ncash_rate = {KRW = "KR_CALL"}\n')
    with pytest.raises(CapabilityError, match="cash_rate names a dated series"):
        loop_knobs(series, "KR")
    zipline = configured(tmp_path, asked={"defaults": {"preset": "zipline"}})
    with pytest.raises(NotImplementedError, match="zipline preset"):
        loop_knobs(zipline, "KR")
