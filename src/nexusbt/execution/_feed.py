"""The session loop's runner, its input half (#918): each session's `SessionInputs` from one
market's `MarketView` and what the run has seen so far, the holdings at each session's start
and each session's valuation prices and traded closes."""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from typing import TYPE_CHECKING

import numpy as np

from nexusbt.contracts import ActionsAt, PriceLimits, SessionInputs

if TYPE_CHECKING:
    import numpy.typing as npt

    from nexusbt.accounting import AccountState
    from nexusbt.contracts import MarketView
    from nexusbt.execution import StepResult

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _us(ts: dt.datetime) -> int:
    return (ts - _EPOCH) // dt.timedelta(microseconds=1)


@dataclasses.dataclass(slots=True)
class Feed:
    """`inputs(t, state, weight)` gives session `t`, a calendar position, with the holdings
    `state` has at its start; `seen(result)` takes what the loop made of it. Sessions go one
    after another from `view.first`. The history it gives the loop is the whole run's:
    `held_at_starts` every session's start, the session before the run's with its first
    holding; `past_prices` every session's mark and valid raw close; `last_close` each name's
    last valid raw close of an earlier session, from before the run on
    (`MarketView.close_before`), with that session's start (5.6.3 (6)); and `prev_mark` the
    previous session's valuation prices (`None` at the run's first). A valid raw close is
    one above 0, a `no_trade` bar's reference close included (#918 Decisions, 6)."""

    view: MarketView
    adv_window: int = 20  # 5.6.6's `adv_window`
    next_session: int = -1
    starts: list[tuple[int, dt.datetime, npt.NDArray[np.int64]]] = dataclasses.field(
        default_factory=list)  # fmt: skip
    past: list[tuple[int, npt.NDArray[np.float64], npt.NDArray[np.float64]]] = (
        dataclasses.field(default_factory=list))  # fmt: skip
    last_close: npt.NDArray[np.float64] = dataclasses.field(init=False)
    last_open_us: npt.NDArray[np.int64] = dataclasses.field(init=False)
    pending: SessionInputs | None = None

    def __post_init__(self) -> None:
        v, n = self.view, len(self.view.instruments)
        if (v.close_before is None) != (v.close_before_session is None):
            raise AssertionError("a view's closes before the run without their sessions, or"
                                 " the sessions without the closes")  # fmt: skip
        self.next_session = v.first
        self.last_close = np.full(n, np.nan) if v.close_before is None else v.close_before.copy()
        self.last_open_us = np.zeros(n, np.int64)
        if v.close_before_session is not None:
            for j, t in enumerate(v.close_before_session.tolist()):
                self.last_open_us[j] = _us(v.ts_open[t]) if t >= 0 else 0

    def _actions_at(self, t: int) -> ActionsAt:
        """The resolver at session `t`'s start; before the calendar's first, a day before it."""
        ts = self.view.ts_open[t] if t >= 0 else self.view.ts_open[0] - dt.timedelta(days=1)
        return ActionsAt(ts, self.view.actions(ts))

    def inputs(self, t: int, state: AccountState,
               weight: npt.NDArray[np.float64] | None = None) -> SessionInputs:  # fmt: skip
        """Session `t` as the loop reads it, `state` the account at its start."""
        if t != self.next_session or self.pending is not None:
            raise AssertionError(f"session {t} out of turn: {self.next_session} is next")
        v, row = self.view, t - self.view.first
        if not 0 <= row < len(v.open_price):
            raise AssertionError(f"session {t} is outside the view")
        if not self.starts and t > 0:  # before the run, its first holding (`SessionInputs`)
            self.starts.append((t - 1, v.ts_open[t - 1], state.qty.copy()))
        self.starts.append((t, v.ts_open[t], state.qty.copy()))
        close = v.close_price[row]
        actions = self._actions_at(t)
        adv, counted = (None, None) if v.volume is None else self._adv(t, actions)
        self.pending = SessionInputs(
            session=t, open_price=v.open_price[row], close_price=close, mark=close,
            lot=v.lot, minor_unit=v.minor_unit, weight=weight, obs_status=v.obs_status[row],
            halted_full_day=None if v.halted_full_day is None else v.halted_full_day[row],
            snapshot_id=v.snapshot_id, producer=v.producer, actions=actions,
            before=self._actions_at(t - 1), instruments=v.instruments,
            prev_mark=self.past[-1][1] if self.past else None,
            held_at_starts=tuple(self.starts), past_prices=tuple(self.past),
            calendar=v.calendar, currency=v.currency, delistings=v.delistings,
            after_the_fact=v.actions(None), last_close=self.last_close.copy(),
            last_close_open_us=self.last_open_us.copy(),
            volume=None if v.volume is None else v.volume[row], adv=adv, adv_sessions=counted,
            open_auction_volume=(None if v.open_auction_volume is None
                                 else v.open_auction_volume[row]),
            limits=self._limits(row),
            statutory_bps=None if v.statutory_bps is None else v.statutory_bps[row],
            new_listing=None if v.listing_session is None else v.listing_session == t,
        )  # fmt: skip
        return self.pending

    def _window(self, t: int) -> tuple[int, npt.NDArray[np.float64], npt.NDArray[np.int8]]:
        """The raw volume and state codes of calendar positions `low..t-1`, the ADV window of
        session `t` (5.6.6), from the view and the rows it holds before its first; a position
        neither holds is no bar."""
        v, low = self.view, max(0, t - self.adv_window)
        n, held = len(v.instruments), 0 if v.volume_before is None else len(v.volume_before)
        volume, status = np.full((t - low, n), np.nan), np.full((t - low, n), -1, np.int8)
        for k, p in enumerate(range(low, t)):
            if p >= v.first and v.volume is not None:
                volume[k], status[k] = v.volume[p - v.first], v.obs_status[p - v.first]
            elif p >= v.first - held and v.volume_before is not None:
                r = p - (v.first - held)
                volume[k] = v.volume_before[r]
                if v.status_before is not None:
                    status[k] = v.status_before[r]
        return low, volume, status

    def _adv(
        self, t: int, actions: ActionsAt
    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.int64]]:
        """Session `t`'s `ADV_t` and the count of its sessions (5.6.6): over t-20..t-1, a
        `traded` bar's volume and a `no_trade` bar's 0, each brought to t's units by the
        quantity factor of every `split_and_total` event that took effect after its session's
        start and by t's, as the resolver reads them at t's start (5.3.3, 5.3.4). A `traded`
        bar's null volume is no observation, nor is one that an event without a quantity
        factor leaves unadjustable (4.6); `halted`, `missing` and no bar are none either
        (#1087 Decisions, 1). NaN and 0 where no session counts."""
        low, volume, status = self._window(t)
        opens = self.view.ts_open
        columns = {name: c for c, name in enumerate(self.view.instruments)}
        for chain in actions.actions.chains.values():
            c, at = columns.get(chain.instrument_id), chain.ts_effective
            if c is None or at is None or not chain.effective or chain.terms_pending:
                continue
            if chain.affects != "split_and_total":
                continue
            e = bisect.bisect_left(opens, at)  # the first session opening at or after it
            if not low < e <= t:
                continue
            factor = chain.effects.share_factor
            known = factor is not None and math.isfinite(factor) and factor > 0
            volume[: e - low, c] *= factor if factor is not None and known else math.nan
        traded = (status == 0) & np.isfinite(volume)
        idle = status == 1  # `no_trade`: a session held with no trades counts as 0
        counted = (traded | idle).sum(axis=0).astype(np.int64)
        total = np.where(traded, volume, 0.0).sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            adv = np.where(counted > 0, total / np.maximum(counted, 1), np.nan)
        return adv, counted

    def _limits(self, row: int) -> PriceLimits | None:
        """The view's limit facts of one session; the reference's fallback is each name's last
        valid raw close before it, across a halt (5.6.5, #1086 Decisions)."""
        given = self.view.price_limits
        if given is None:
            return None
        cells = {f.name: getattr(given, f.name)[row] for f in dataclasses.fields(given)}
        return PriceLimits(**cells | {"previous_close": self.last_close.copy()})

    def seen(self, result: StepResult) -> None:
        """What the loop made of the pending session: its valuation prices, and its valid
        closes, each its name's last close."""
        inputs, self.pending = self.pending, None
        if inputs is None:
            raise AssertionError("seen() without a session given by inputs()")
        close = inputs.close_price
        valid = np.isfinite(close) & (close > 0)  # #918 Decisions, 6: a reference close too
        self.past.append((inputs.session, result.mark.copy(), np.where(valid, close, np.nan)))
        self.last_close[valid] = close[valid]
        self.last_open_us[valid] = _us(self.view.ts_open[inputs.session])
        self.next_session = inputs.session + 1
