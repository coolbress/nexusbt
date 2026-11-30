"""Spec 5.6.13 and 5.6.12 in the thin run (#916): the held exits and cash mergers it does not
build stop. X in won, 100 shares at 10,000; the terminal session is Monday's."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import (
    ActionsAt,
    CapabilityError,
    DelistingPolicy,
    ResolvedActions,
    SessionInputs,
)
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
DAYS = tuple(dt.date.fromisoformat(f"2024-{d}") for d in
             ("03-28", "03-29", "04-01", "04-02", "04-03"))  # fmt: skip
OPEN = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)  # 09:00 Seoul
KNOWN = dt.datetime(2024, 3, 1, tzinfo=dt.UTC)
MONDAY = 2


def exit_row(status: str = "unobserved", **more: Any) -> dict[str, Any]:
    """A TDS 5.13 row of X, last traded on Friday and leaving on Monday."""
    return {"delisting_id": "L", "instrument_id": "X", "last_trading_date": DAYS[1],
            "exit_date": DAYS[MONDAY], "ref_date": DAYS[1], "ref_price": 10_000.0,
            "exit_value_status": status, "ret_observed": None,
            "handled_by_event_id": None} | more  # fmt: skip


def merger(**more: Any) -> dict[str, Any]:
    """A cash merger of X at 11,000 won a share, effective at Monday's open."""
    return {"event_id": "M", "instrument_id": "X", "kind": "cash_merger",
            "ts_effective": OPEN[MONDAY], "ts_announced": KNOWN, "ts_terms_available": KNOWN,
            "status": "effective", "revision_of": None,
            "cash_per_share": 11_000.0} | more  # fmt: skip


def late_merger() -> dict[str, Any]:
    """First known an hour after Monday's start: the earlier of the two times is read."""
    known = OPEN[MONDAY] + dt.timedelta(hours=1)
    return merger(ts_announced=known, ts_terms_available=known)


def at(day: int, rows: list[dict[str, Any]]) -> ActionsAt:
    chains = resolve(pa.Table.from_pylist(rows), OPEN[day]).chains if rows else {}
    return ActionsAt(OPEN[day], ResolvedActions(chains))


def step(qty: int, day: int = MONDAY, delistings: tuple[dict[str, Any], ...] = (),
         actions: list[dict[str, Any]] | None = None, held_at: dict[int, int] | None = None,
         config: SimConfig | None = None) -> StepResult:  # fmt: skip
    """Session `day` with `qty` shares of X held at its start."""
    shares, bar = np.array([qty]), np.array([10_000.0])
    state = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    starts = tuple((n, OPEN[n], np.array([q])) for n, q in (held_at or {}).items())
    inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 0,
                           actions=at(day, actions or []), before=at(day - 1, actions or []),
                           instruments=("X",), prev_mark=bar, calendar=DAYS, currency="KRW",
                           held_at_starts=starts, delistings=delistings)  # fmt: skip
    return step_session(state, None, inputs, config or SimConfig())


def test_unobserved_delisting_held_E18() -> None:  # noqa: N802 - plan's name
    with pytest.raises(CapabilityError) as raised:
        step(100, delistings=(exit_row(),))
    assert str(raised.value) == (
        "CapabilityError [E18]\n"
        "  layer  config — delistings delisting L\n"
        "  what   a held delisting whose exit value is unobserved is not built yet\n"
        "  where  delistings, on delisting L of X, read at the session of 2024-04-01\n"
        "  why    5.6.13 values it by [delisting] policy, and going on would keep the holding"
        " at its last price\n"
        "  fix    end the run before 2024-04-01\n"
        "  more   spec 5.6.13 and 6.6 E18; ticket T3.11")  # fmt: skip
    # An exit date that is no session: the first session after it is the terminal one.
    with pytest.raises(CapabilityError, match="read at the session of 2024-04-01"):
        step(100, delistings=(exit_row(exit_date=dt.date(2024, 3, 30)),))


def test_estimated_delisting_held_E18() -> None:  # noqa: N802 - beside the plan's
    # #916 Decisions, 1: under every policy, `observed_only` and a given range included.
    row = exit_row("estimated", ret_policy=-0.3, ret_lo=-0.8, ret_hi=-0.1)
    for policy in DelistingPolicy:
        with pytest.raises(CapabilityError, match="exit value is estimated is not built"):
            step(100, delistings=(row,), config=SimConfig(delisting_policy=policy))


def test_delisting_off_its_terminal_session_or_not_held_does_not_stop() -> None:
    assert step(100, 1, (exit_row(),)).state.qty.tolist() == [100]  # before it
    assert step(0, delistings=(exit_row(),)).state.qty.tolist() == [0]
    other = exit_row(instrument_id="Y")  # outside the market block
    assert step(100, delistings=(other,)).state.qty.tolist() == [100]


def test_delisting_with_an_order_still_live_stops() -> None:
    # Nothing held, a buy of 100 due at Monday's open: not filled as X leaves.
    state = o.add(AccountState.start(1, 2_000_000), instrument_idx=0, side=Side.BUY,
                  requested_qty=100, decision_price=1e4, eligible_from_session=MONDAY)  # fmt: skip
    bar = np.array([10_000.0])
    inputs = SessionInputs(MONDAY, bar, bar, bar, np.ones(1, np.int64), 0, instruments=("X",),
                           calendar=DAYS, delistings=(exit_row(),))  # fmt: skip
    with pytest.raises(NotImplementedError, match="of a live order"):
        step_session(state, None, inputs, SimConfig())
    ended, _ = o.cancel(state, 0, "replaced")  # an order with nothing left: no stop
    assert step_session(ended, None, inputs, SimConfig()).state.qty.tolist() == [0]


@pytest.mark.parametrize(("qty", "row", "what"), [
    (-100, exit_row(), "short holding"),
    (100, exit_row(handled_by_event_id="M"), "a corporate action handles"),
    (100, exit_row("observed", ret_observed=-0.4), "terminal entitlement"),
])  # fmt: skip
def test_held_delisting_not_built_stops(qty: int, row: dict[str, Any], what: str) -> None:
    with pytest.raises(NotImplementedError, match=what):
        step(qty, delistings=(row,))


def test_cash_merger_held_E18() -> None:  # noqa: N802 - plan's name
    with pytest.raises(CapabilityError) as raised:
        step(100, actions=[merger()])
    assert str(raised.value) == (
        "CapabilityError [E18]\n"
        "  layer  config — corporate_actions cash_merger M\n"
        "  what   a held cash merger is not built yet\n"
        "  where  corporate_actions, on cash_merger M of X, read at the session of 2024-04-01\n"
        "  why    5.6.12 turns the holding into a receivable of q x cash_per_share, and going"
        " on would keep it at its last price\n"
        "  fix    end the run before 2024-04-01\n"
        "  more   spec 5.6.12 and 6.6 E18; ticket T3.11")  # fmt: skip
    # Its cash not yet published: it still takes effect, and is not passed over.
    with pytest.raises(CapabilityError, match="a held cash merger"):
        step(100, actions=[merger(ts_terms_available=OPEN[4], cash_per_share=None)])
    # First known after its effective session: held then, sold since, E18 too.
    with pytest.raises(CapabilityError, match="a held cash merger"):
        step(0, 3, actions=[late_merger()], held_at={1: 100, MONDAY: 100})


def test_cash_merger_not_held_does_not_stop() -> None:
    # #916 Decisions, 2: on time with its cash out or not, and one read late.
    for row in (merger(), merger(ts_terms_available=OPEN[4], cash_per_share=None)):
        assert step(0, actions=[row]).state.qty.tolist() == [0]
    for held_at in ({1: 0, MONDAY: 0}, None):  # no order ever: not held, the starts or none
        assert step(0, 3, actions=[late_merger()], held_at=held_at).state.qty.tolist() == [0]


def test_cash_merger_not_built_stops() -> None:
    with pytest.raises(NotImplementedError, match="cash merger of a short holding"):
        step(-100, actions=[merger()])
    # Read late, nothing held now, and the starts say the name was: E18 above. Where they do
    # not say and the name has had an order, it stops without saying which.
    state = o.add(AccountState.start(1, 0), instrument_idx=0, side=Side.SELL, requested_qty=100,
                  decision_price=10_000.0, eligible_from_session=4)  # fmt: skip
    bar, rows = np.array([10_000.0]), [late_merger()]
    inputs = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 0, actions=at(3, rows),
                           before=at(MONDAY, rows), instruments=("X",), calendar=DAYS)  # fmt: skip
    with pytest.raises(NotImplementedError, match="without the holding then"):
        step_session(state, None, inputs, SimConfig())
