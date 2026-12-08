"""3.9 rule 3, the `costs` place, and the not-shown cost lines (#1085 Decisions 2, 9, 10 and
13): made from the statutory rates the loop read, (sessions, instruments, `STATUTORY`)."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from nexusbt.api._details import _not_shown
from nexusbt.api._headline import booked_costs, costs_said, statutory_said
from nexusbt.contracts import STATUTORY

pytestmark = pytest.mark.unit
DAYS = [dt.date(2020, 12, 30), dt.date(2021, 1, 4), dt.date(2022, 1, 3)]
ON = {"cost_profile": "none", "statutory": True}


def rates(*cells: tuple[str, str], sessions: slice = slice(None)) -> np.ndarray:
    """2 instruments; each (side, component) of `cells` at 5 bp on the second, in `sessions`."""
    out = np.zeros((len(DAYS), 2, len(STATUTORY)))
    for cell in cells:
        out[sessions, 1, STATUTORY.index(cell)] = 5.0
    return out


def test_a_booked_charge_is_named_from_its_row() -> None:
    """Decision 13: `{market} sale tax`, `sale fee`, `buy tax`, `buy fee`, once each, by
    `, `."""
    tax = rates(("sell", "tax"))
    assert statutory_said(ON, "KR", tax, DAYS) == "booked (KR sale tax)"
    every = rates(("sell", "other"), ("buy", "tax"), ("sell", "tax"), ("buy", "other"))
    assert statutory_said(ON, "US", every, DAYS) == (
        "booked (US buy tax, US buy fee, US sale tax, US sale fee)")  # fmt: skip
    assert booked_costs(ON, statutory_said(ON, "KR", tax, DAYS)) == (
        "own costs not set · statutory charges booked (KR sale tax)")  # fmt: skip


def test_rows_that_cover_part_of_the_run() -> None:
    """Decision 2: the years of the sessions a rate covers, where another has none."""
    part = rates(("sell", "tax"), sessions=slice(1, None))
    assert statutory_said(ON, "KR", part, DAYS) == "booked 2021-2022 only (rest unverified)"


def test_not_booked_says_why() -> None:
    """Decisions 2 and 10: no verified row, or the switch off, which wins."""
    assert statutory_said(ON, "KR", None, DAYS) == "not booked (no verified row)"
    assert statutory_said(ON, "KR", rates(), DAYS) == "not booked (no verified row)"
    off = ON | {"statutory": False}
    taxed = rates(("sell", "tax"))
    assert statutory_said(off, "KR", taxed, DAYS) == "not booked ([costs] statutory = false)"


def test_a_preset_run_says_its_slippage() -> None:
    """3.9 rule 3, 5.6.15: a `preset="zipline"` run's place reads its slippage and commission,
    whatever its `assumptions` hold (#923; #1085 Decision 15)."""
    sim = {"fill_model": "zipline-close-v1", "slippage_bps": 5.0}
    preset = {"sim_config": sim, "assumptions": [booked_costs(ON, "not booked (no verified row)")]}
    assert costs_said(preset) == (
        "slippage 5 bp · commission per_share(0.001) · no statutory charges included")  # fmt: skip


def test_not_shown_lines_end_by_state() -> None:
    """Decision 9: under `none`, `statutory charges only` when one was booked, else
    `no costs booked`; under `bps` the line waits for its ticket."""

    def manifest(sim: dict[str, object], statutory: str) -> dict[str, object]:
        return {"sim_config": sim, "assumptions": ["no fill cap", booked_costs(sim, statutory)]}

    booked = manifest(ON, "booked (KR sale tax)")
    assert costs_said(booked) == "own costs not set · statutory charges booked (KR sale tax)"
    assert _not_shown(booked, "later") == (
        "not shown: no costs of your own were set (statutory charges only)")  # fmt: skip
    for why in ("not booked (no verified row)", "not booked ([costs] statutory = false)"):
        assert _not_shown(manifest(ON, why), "later") == (
            "not shown: no costs of your own were set (no costs booked)")  # fmt: skip
    bps = {"cost_profile": "bps", "bps": {"buy": 5.0, "sell": 25.0}, "statutory": True}
    assert _not_shown(manifest(bps, "booked (KR sale tax)"), "later") == "later"
