"""3.11 `[defaults] capital`: the default is given by the base currency (#1013)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from nexusbt.config import Config, _load_layers, _manifest_settings
from nexusbt.config._places import Place
from nexusbt.contracts import ConfigError
from nexusbt.execution._sizing import target_shares

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_data_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)


def load(markets: dict[str, str], **given: Any) -> Config:
    layer = {"defaults": given} if given else {}
    return _load_layers(None, run=[(Place.CLI, layer)], markets=markets)


def capital(config: Config) -> tuple[Any, Any]:
    entry = _manifest_settings(config)["config"]["defaults.capital"]
    return config.values["defaults"]["capital"], entry["place"]


@pytest.mark.parametrize(
    ("markets", "given", "want"),
    [
        ({"KR": "KRW"}, {}, 1_000_000_000),
        ({"KR": "KRW", "US": "USD"}, {}, 1_000_000_000),
        ({"US": "USD"}, {}, 1_000_000),
        ({"KR": "KRW", "US": "USD"}, {"base_ccy": "USD"}, 1_000_000),
    ],
)
def test_default_capital_follows_base_currency(
    markets: dict[str, str], given: dict[str, Any], want: int
) -> None:
    """When no capital is given, then the base currency's default is the value, at `default`."""
    assert capital(load(markets, **given)) == (want, "default")


def test_base_currency_without_a_default_is_e16() -> None:
    """When the base currency has no default and no capital is given, then E16 names both."""
    with pytest.raises(ConfigError) as caught:
        load({"EU": "EUR"})
    text = str(caught.value)
    assert caught.value.code == "E16"
    assert "[defaults] capital" in text
    assert "EUR" in text


def test_a_capital_given_wins_even_without_a_default_for_the_currency() -> None:
    """When capital is given, then a base currency with no default is not an error."""
    assert capital(load({"EU": "EUR"}, capital=5)) == (5, "CLI")


def test_a_capital_given_wins_over_the_table() -> None:
    assert capital(load({"US": "USD"}, capital=2_000)) == (2_000, "CLI")


@pytest.mark.parametrize(
    ("place", "want"),
    [("file", "nexusbt.toml"), ("strategy", "strategy"), ("backtest", "backtest()")],
)
def test_a_capital_given_at_each_place_wins_and_skips_the_table(
    place: str, want: str, tmp_path: Path
) -> None:
    """A capital at the file, the strategy or backtest() is kept, for a currency with a default
    and for one without."""
    for market, ccy in (("US", "USD"), ("EU", "EUR")):
        path = None
        strategy: dict[str, Any] = {}
        run: list[tuple[Place, dict[str, Any]]] = []
        if place == "file":
            path = tmp_path / "nexusbt.toml"
            path.write_text("[defaults]\ncapital = 7\n", encoding="utf-8")
        elif place == "strategy":
            strategy = {"defaults": {"capital": 7}}
        else:
            run = [(Place.BACKTEST, {"defaults": {"capital": 7}})]
        config = _load_layers(path, strategy=strategy, run=run, markets={market: ccy})
        assert capital(config) == (7, want)


@pytest.mark.parametrize(("ccy", "market", "minor_unit", "price"),
                         [("KRW", "KR", 0, 5_000.0), ("USD", "US", 2, 150.0)])  # fmt: skip
def test_default_capital_gives_a_name_a_target_that_is_not_zero(
    ccy: str, market: str, minor_unit: int, price: float
) -> None:
    """The default is large enough to trade: sizing a one-in-ten weight gives whole shares."""
    value = load({market: ccy}).values["defaults"]["capital"] * 10**minor_unit
    target = target_shares(np.array([0.1]), value, np.array([price]), np.array([1]), minor_unit)
    assert target[0] > 0
