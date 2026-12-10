"""ID constant, column sets, units, policies, errors, shared frame and context types; no deps.

The 2.4 shared types, declared empty, and the 6.6 error classes. `ID_COLUMN`,
`ENGINE_COLUMNS`, `Unit`, `Currency`, `Phase` and the schema version constants
are T0.3's (#48); the 26 policy enums are the ones 2.4 names (#68); the
E1~E39 messages are T0.4's (#49), the `layer` lines and E40~E49 T0.4b's, E50 #873's.
"""

# The 6.6 class names are the spec's: warnings and notices do not end in `Error`.
# ruff: noqa: N818

from __future__ import annotations

import datetime as dt
import inspect
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from functools import cache
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NewType, Protocol, Self

from nexusbt.contracts._terminal import HeldPath as HeldPath
from nexusbt.contracts._terminal import TerminalBasis as TerminalBasis
from nexusbt.contracts._terminal import TerminalRule as TerminalRule
from nexusbt.contracts._terminal import terminal_value as terminal_value

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt
    import pyarrow as pa

#: The instrument key, in data, internals, outputs, the API and documents alike (spec header
#: "Identifier name"). The only place in code that spells it; there is no alias.
ID_COLUMN = "instrument_id"

#: Versions of the artifacts a run writes (spec 2.4).
RUN_SCHEMA = "nexusbt-run/2"
EVENTS_SCHEMA = "nexusbt-events/1"
CHECKPOINT_SCHEMA = "nexusbt-checkpoint/1"

#: What a shareable file writes in place of a path, and of a name that is this machine's
#: folder's (spec 5.9.2, 5.9.3; #919, #1003).
LOCAL, FOLDER = "<local path>", "<folder name>"

#: An ISO 4217 alpha-3 code, or one the snapshot manifest declares under `currencies` (TDS 3.4).
#: An open set, so a string type rather than an enum.
Currency = NewType("Currency", str)


class Unit(StrEnum):
    """The unit vocabulary of TDS 3.4. Ratios are `ratio` (1 = 100%); there is no `pct`."""

    CCY = "ccy"
    LCY = "LCY"
    SHARES = "shares"
    CONTRACTS = "contracts"
    RATIO = "ratio"
    BP = "bp"
    COUNT = "count"
    DAYS = "days"
    INDEX_POINTS = "index_points"
    PRICE = "price"
    NONE = "none"


#: Dataset → the columns the engine must read from it (spec 4.6), names only; their types are TDS
#: chapter 5's, checked when a snapshot is opened. "every column" rows hold the whole TDS table;
#: a column a 4.6 row marks "+ optional" is not here. Each list is in the spec's order,
#: space-separated, with `ID_COLUMN` for the key's name.
ENGINE_COLUMNS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        dataset: frozenset(names.split())
        for dataset, names in {
            "instruments": f"{ID_COLUMN} asset_class category market venue_mic calendar_id"
            " currency issuer_id name listed_on listed_on_censored last_session delisted_on"
            " lot_size multiplier is_synthetic index_kind",
            "instrument_symbols": f"{ID_COLUMN} symbol_type symbol venue_mic valid_from valid_to"
            " ts_known_from ts_known_to",
            "calendar_sessions": "calendar_id session_date ts_open ts_close is_half_day",
            "bars": f"{ID_COLUMN} session_date open high low close volume value_traded obs_status",
            "tradability_daily": f"{ID_COLUMN} session_date status_known halted_full_day"
            " limit_up_close limit_down_close locked_up locked_down price_limit_ratio"
            " up_limit_price down_limit_price reference_price admin_status",
            # every column, TDS 5.11
            "corporate_actions": f"event_id {ID_COLUMN} kind ex_date ts_effective record_date"
            " declared_date pay_date pay_date_status resolution_date resolution_body"
            " ts_announced"
            " ts_terms_available ratio_num ratio_den ratio_new_per_old new_instrument_id"
            " cash_per_share currency gross_or_net subscription_price price_factor share_factor"
            " affects factor_method factor_ref_price revision_of status source evidence_id",
            # every column, TDS 5.13
            "delistings": f"delisting_id {ID_COLUMN} last_trading_date exit_date ts_exit_known"
            " delist_type crsp_dlstcd_equiv ref_date ref_price exit_value_status ret_observed"
            " ret_observed_includes_distributions ts_value_available ret_policy ret_lo ret_hi"
            " policy_id pay_date handled_by_event_id reason_code evidence_id",
            "market_rules": "rule_id market rule_kind venue_group valid_from valid_to price_from"
            " price_to tick_size limit_ratio source verified",
            "fx_rates": "base quote rate_kind obs_date ts_event ts_available rate source",
        }.items()
    }
)


class Phase(IntEnum):
    """The processing phases at one UTC instant, in the order of spec 5.6.3.

    Members compare in that order, so a `(ts, phase, sleeve)` key sorts the event queue.
    """

    SESSION_START = 0
    OPEN = 1
    INTRADAY = 2
    CLOSE_FILL = 3
    CLOSE_MARK = 4
    DECISION = 5
    SESSION_END = 6


# The policy enums of spec 2.4: one per 3.11 key with two or more closed choices. Values are
# the choice strings of that key's Validation cell; member names follow `Unit`'s rule.


class DelistingPolicy(StrEnum):
    """`[delisting] policy` (5.6.13). `LAST_PRICE` is the `zipline` preset's alone: no place a
    person writes accepts it (#924 Decisions, 2)."""

    OBSERVED_THEN_POLICY = "observed_then_policy"
    OBSERVED_ONLY = "observed_only"
    LO = "lo"
    HI = "hi"
    LAST_PRICE = "last_price"


class RightsPolicy(StrEnum):
    """`[corporate_actions] rights` (5.6.12)."""

    LAPSE = "lapse"
    FAIL = "fail"


class UnsupportedPolicy(StrEnum):
    """`[corporate_actions] unsupported` (5.6.12)."""

    FAIL = "fail"
    CASH_AT_ADJUSTMENT = "cash_at_adjustment"


class DecimalRatioPolicy(StrEnum):
    """`[corporate_actions] decimal_ratio` (5.6.1, 5.6.10)."""

    EXCLUDE_INSTRUMENT = "exclude_instrument"
    REQUIRE_EXACT = "require_exact"
    LITERAL = "literal"


class BonusSharesTradablePolicy(StrEnum):
    """`[corporate_actions] bonus_shares_tradable` (5.6.10)."""

    AT_EX = "at_ex"
    AT_PAY_DATE = "at_pay_date"


class UnknownInclusionPolicy(StrEnum):
    """`[delisting] unknown_inclusion` (5.6.13)."""

    CONSERVATIVE = "conservative"
    ERROR = "error"


class VerifyPolicy(StrEnum):
    """`[data] verify` (4.4)."""

    MANIFEST = "manifest"
    SCHEMA = "schema"
    FULL = "full"


class PinsPolicy(StrEnum):
    """`[data] pins` (4.2)."""

    INDEX = "index"
    INDEX_ROOT = "index+root"


class FallbacksPolicy(StrEnum):
    """`[data] fallbacks` (4.5)."""

    WARN = "warn"
    FAIL = "fail"


class TiebreakPolicy(StrEnum):
    """`[portfolio] tiebreak` (3.7, 5.4.2)."""

    HASH = "hash"
    ID = "id"


class BandEntriesPolicy(StrEnum):
    """`[portfolio] band_entries` (5.5.3, 5.6.7)."""

    SKIP = "skip"
    BUY = "buy"


class AccountTypePolicy(StrEnum):
    """`[account] type` (5.6.7a)."""

    CASH = "cash"
    MARGIN = "margin"


class OrderTypePolicy(StrEnum):
    """`[execution] order` (3.7)."""

    MARKET = "market"
    LIMIT = "limit"


class ExecutionAtPolicy(StrEnum):
    """`[execution] at` (3.7)."""

    OPEN = "open"
    CLOSE = "close"


class BandModePolicy(StrEnum):
    """`[execution] band_mode` (5.6.7)."""

    EDGE = "edge"
    TARGET = "target"


class LimitFillPolicy(StrEnum):
    """`[execution] limit_fill` (5.6.4)."""

    THROUGH = "through"
    TOUCH = "touch"


class VolumeCapPolicy(StrEnum):
    """`[execution] volume_cap` (5.6.6)."""

    SESSION = "session"
    PRIOR = "prior"


class UnknownTradabilityPolicy(StrEnum):
    """`[execution] unknown_tradability` (5.6.5)."""

    ASSUME_TRADABLE = "assume_tradable"
    BLOCK = "block"


class CostProfilePolicy(StrEnum):
    """`[costs] profile` (5.6.8)."""

    NONE = "none"
    BPS = "bps"
    REALISTIC = "realistic"


class TaxesProfilePolicy(StrEnum):
    """`[taxes] profile` (5.6.11a)."""

    NONE = "none"
    CUSTOM = "custom"


class TaxesPayPolicy(StrEnum):
    """`[taxes] pay` (5.6.11a)."""

    REPORT = "report"
    CASH = "cash"


class TaxesBasisPolicy(StrEnum):
    """`[taxes.groups.<name>] basis` (5.6.11a)."""

    AVERAGE = "average"
    FIFO = "fifo"


class LabelEntryPolicy(StrEnum):
    """`[evaluate] label_entry` (5.8)."""

    NEXT_OPEN = "next_open"
    CLOSE = "close"


class EvaluateTargetPolicy(StrEnum):
    """`[evaluate] target` (5.8)."""

    FWD_RETURN = "fwd_return"
    FWD_RETURN_ADJ = "fwd_return_adj"


class RoundingModePolicy(StrEnum):
    """`[rounding.<MARKET>] mode` (5.6.1)."""

    HALF_UP = "half_up"
    HALF_EVEN = "half_even"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class FactorFrame:
    """One factor's scores at the decisions of a run (2.4). `table` holds one row per decision
    and instrument: `market` (the sleeve), `session_date`, `decision_ts`, `instrument_id` and
    `score` (float64); a `universe` column (boolean, null = unknown) is read when present."""

    table: pa.Table


@dataclass(frozen=True, slots=True)
class TargetFrame:
    """5.5.1's table, sorted by `(decision_id, selected_rank, instrument_id)`; and `coverage`,
    one row per decision: `decision_id` and 3.7's `n_tied_at_cutoff`."""

    table: pa.Table
    coverage: pa.Table


@dataclass(frozen=True, slots=True)
class TargetState: ...


@dataclass(frozen=True, slots=True)
class DecisionGrid:
    """The decisions of a run on its schedule calendar, in time order (5.1.3).

    `market` is the market whose calendar the schedule runs on and `clock` the rule that gave
    it; `start` and `end` are the run's first and last session (5.1.6). Decision i is on
    session `session_dates[i]` and may use what was available by `decision_ts[i]` (UTC)."""

    market: str
    calendar_id: str
    clock: str
    start: dt.date
    end: dt.date
    session_dates: tuple[dt.date, ...]
    decision_ts: tuple[dt.datetime, ...]


@dataclass(frozen=True, slots=True)
class DecisionContext:
    """5.1.3: what one decision of one sleeve is taken on. With the same strategy, snapshot,
    policies and anchor, the same context gives the same canonical target (INV-08)."""

    decision_id: str  # f"{sleeve_id}:{session_date:%Y%m%d}:{clock}"
    snapshot_id: str
    snapshot_semantic_hash: str  # TDS 4.5 semantic hash
    sleeve_id: str  # market key (TDS markets)
    calendar_id: str  # schedule calendar
    session_date: dt.date  # session date of the schedule calendar
    decision_ts: dt.datetime  # UTC
    clock: str
    availability_policy: str | None  # tds.json policies.availability_default; None: not declared
    scheduled: bool  # is the decision on the schedule (False for a screen preview)
    anchor_decision_id: str | None  # where the target-state recursion starts; None: not used


@dataclass(frozen=True, slots=True, eq=False)
class Param[T]:
    """3.7 `nx.param`: a value a run may set by name, standing where a number goes. Two params
    are the same only when they are one object; a name not given is the global variable that
    holds it in the module that builds the strategy."""

    default: T
    grid: tuple[T, ...] | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class DecisionInputs: ...


@dataclass(frozen=True, slots=True)
class SchemaRegistry:
    """What a snapshot's datasets hold, for `pipeline` to bind column names against (2.5).

    `columns`: per dataset name, its (column, TDS type) pairs in the order the package resolves
    them."""

    columns: Mapping[str, tuple[tuple[str, str | None], ...]]


class ActionEffects(Protocol):
    """The price and quantity effects of a resolved version; None is "none" (5.3.3a 5)."""

    @property
    def price_factor(self) -> float | None: ...
    @property
    def share_factor(self) -> float | None: ...
    @property
    def ratio_num(self) -> int | None: ...
    @property
    def ratio_den(self) -> int | None: ...
    @property
    def cash_per_share(self) -> float | None: ...
    @property
    def pay_date(self) -> dt.date | None: ...
    @property
    def pay_date_status(self) -> str | None: ...
    @property
    def currency(self) -> str | None: ...
    @property
    def gross_or_net(self) -> str | None: ...
    @property
    def ratio_new_per_old(self) -> float | None: ...
    @property
    def new_instrument_id(self) -> str | None: ...


class Resolution(Protocol):
    """One chain at a cutoff, as the resolver gives it (5.3.3a): `event_id` None while no
    version is known; `effects` empty unless `effective`, amounts empty while `terms_pending`."""

    @property
    def chain_id(self) -> str: ...
    @property
    def instrument_id(self) -> str: ...
    @property
    def event_id(self) -> str | None: ...
    @property
    def ts_effective(self) -> dt.datetime | None: ...
    @property
    def ts_terms(self) -> dt.datetime | None: ...
    @property
    def effective(self) -> bool: ...
    @property
    def terms_pending(self) -> bool: ...
    @property
    def status(self) -> str | None: ...
    @property
    def late_discovered(self) -> bool: ...
    @property
    def affects(self) -> str | None: ...
    @property
    def kind(self) -> str | None: ...
    @property
    def share_factor_column(self) -> float | None: ...
    @property
    def effects(self) -> ActionEffects: ...


@dataclass(frozen=True, slots=True)
class ResolvedActions:
    """`Snapshot.actions(market, cutoff)` (5.3.3a): the market's chains by chain id, ascending."""

    chains: Mapping[str, Resolution]


@dataclass(frozen=True, slots=True)
class ActionsAt:
    """The resolver's result at a session's start, and that session's `ts_open` (5.6.3 (1)(a))."""

    ts_open: dt.datetime
    actions: ResolvedActions


@dataclass(frozen=True, slots=True)
class PriceLimits:
    """One session's price-limit facts of a market whose rules pack has `price_limits` (5.6.5),
    one cell per instrument of the market block; a float NaN is a null. `up_price`,
    `down_price`, `ratio` and `reference` are `tradability_daily`'s `up_limit_price`,
    `down_limit_price`, `price_limit_ratio` and `reference_price`; `previous_close` the raw
    close the reference falls back to; `pack_ratio` the ratio of `market_rules`' `price_limit`,
    else of the pack's table, for that market and date. `locked_up` and `locked_down`: 1 true,
    0 false, -1 null or the column absent. `liquidation_trading`: `admin_status` is
    `liquidation_trading`, a session without limits."""

    up_price: npt.NDArray[np.float64]
    down_price: npt.NDArray[np.float64]
    ratio: npt.NDArray[np.float64]
    reference: npt.NDArray[np.float64]
    previous_close: npt.NDArray[np.float64]
    pack_ratio: npt.NDArray[np.float64]
    locked_up: npt.NDArray[np.int8]
    locked_down: npt.NDArray[np.int8]
    liquidation_trading: npt.NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class SessionInputs:
    """One session of one market as the session loop reads it (5.6.3), one cell per instrument
    of the market block. `session` is its position in the market's calendar. `open_price` and
    `close_price` are the raw prices (NaN: none, as on a halted or missing bar). `mark` is the
    valuation price of `close_mark`: the raw close, or the stale valuation price where there is
    none. With `last_close`, each instrument's last valid raw close of an earlier session (NaN:
    none), and `last_close_open_us`, that session's `ts_open` in UTC microseconds, the loop
    computes the valuation prices itself (5.6.3 (6)) and does not read `mark`; a fraction
    after a halt is then priced anew too (5.6.10), and for a late event's, `past_prices` and
    `held_at_starts` reach back to the last valid raw close before its effective session. A
    valid raw close is one above 0, a `no_trade` bar's reference close included (#918
    Decisions, 6).
    `weight` is the final target of this session's decision, `None` without one.
    `obs_status` is each bar's state as the market block codes it (0 `traded`, 1 `no_trade`,
    2 `halted`, 3 `missing`, 4 a bar that states none, -1 no bar); `None` is every bar traded.
    `halted_full_day` is `tradability_daily`'s flag, `None` where the package has no such
    table (5.6.5: it then blocks by `obs_status` alone). `snapshot_id` and `producer` name
    the package for an error's layer line (6.6); "-" where the caller has none to give.
    `actions` and `before` are the resolver at this session's start and at the previous one's,
    the session before the run at its first (`actions` `None`: no corporate action is read,
    and `before` is then not read either); `instruments` are the block's `instrument_id`s by
    position, and `prev_mark` the previous session's `mark`, the price of a fraction of a
    share (5.6.10). `held_at_starts`: (session, `ts_open`, `qty` before (a)) back to the session
    before a late event's effective one (5.3.3a (6), (10)), or a changed cash dividend's
    ex-date (7); before the run, its first holding. Every session from there on: a late event
    with another share event applied since reads each, and further back, to the session before
    that event's effective one where it took effect earlier (5.3.3a (6)). `past_prices`:
    (session, `mark`, valid raw close) of earlier sessions, a NaN close where the session
    had none and a NaN mark where the name had no price; from the session before a late
    event's effective one on, every one, and the previous session's for an on-time event at
    its start (5.6.10). `delistings` are the package's TDS 5.13 rows, a column's value by its
    name; with any, `calendar` and `instruments` are read (5.6.13), and the rows of names
    gone before this session too. For a held observed exit of a name with a share event or a
    cash distribution, `held_at_starts` has the start of the session of its `ref_date`, where
    that is not this session or the one before; with a cash distribution, every session's from
    the earlier of that one and `last_trading_date`'s on. A runner is #918's to build."""

    session: int
    open_price: npt.NDArray[np.float64]
    close_price: npt.NDArray[np.float64]
    mark: npt.NDArray[np.float64]
    lot: npt.NDArray[np.int64]
    minor_unit: int
    weight: npt.NDArray[np.float64] | None = None
    obs_status: npt.NDArray[np.int8] | None = None
    halted_full_day: npt.NDArray[np.bool_] | None = None
    snapshot_id: str = "-"
    producer: str = "-"
    actions: ActionsAt | None = None
    before: ActionsAt | None = None
    instruments: tuple[str, ...] = ()
    prev_mark: npt.NDArray[np.float64] | None = None
    held_at_starts: tuple[tuple[int, dt.datetime, npt.NDArray[np.int64]], ...] = ()
    past_prices: tuple[tuple[int, npt.NDArray[np.float64], npt.NDArray[np.float64]], ...] = ()
    calendar: tuple[dt.date, ...] = ()  # the market's session dates by position, for pay dates
    currency: str | None = None  # the market's, which a corporate action's cash is checked by
    delistings: tuple[Mapping[str, Any], ...] = ()
    # The resolver over the whole package (cutoff None), read for one thing: the amount after
    # the fact of an entitlement of unknown amount, which no decision reads (5.6.9).
    after_the_fact: ResolvedActions | None = None
    last_close: npt.NDArray[np.float64] | None = None
    last_close_open_us: npt.NDArray[np.int64] | None = None
    # The bars' raw volume (NaN: none given), read only under the `zipline` preset's
    # tradability (5.6.15).
    volume: npt.NDArray[np.float64] | None = None
    # 5.6.6's `ADV_t` per instrument, the mean of the t-based adjusted volume over the sessions
    # of t-20..t-1 that count, and how many count (`adv_min_obs` reads it); NaN and 0 where
    # none does. `None` where the bars' volume is not read.
    adv: npt.NDArray[np.float64] | None = None
    adv_sessions: npt.NDArray[np.int64] | None = None
    # The bars' optional `open_auction_volume` (TDS 5.5), read by an open-phase fill's cap
    # alone (5.6.6); NaN where a cell is null, `None` where the bars hold no such column.
    open_auction_volume: npt.NDArray[np.float64] | None = None
    # `None`: no price-limit rule, as a market whose rules pack has no `price_limits` (5.6.5).
    limits: PriceLimits | None = None
    # 5.6.8's statutory charges, in bp, per instrument (rows) and `STATUTORY` (columns), from
    # the verified rows of this session's date; `None`: no verified row covers the run.
    statutory_bps: npt.NDArray[np.float64] | None = None
    # 5.6.5: true for each instrument whose listing session this is (`MarketView`'s
    # `listing_session`); `None`: none is, as false everywhere.
    new_listing: npt.NDArray[np.bool_] | None = None


#: The columns of `statutory_bps`: (side, component) of a statutory row of 4.7's cost table.
STATUTORY = (("buy", "tax"), ("buy", "other"), ("sell", "tax"), ("sell", "other"))


@dataclass(frozen=True, slots=True, eq=False)
class MarketView:
    """One market of a snapshot as the session loop's runner reads it (2.4; #918), built by
    `data.market_view`. Sessions are by their position in the market's calendar: `calendar`
    and `ts_open` (UTC) hold every session; the arrays' rows run from position `first`, one
    per session, and their columns are `instruments`. `open_price` and `close_price` are the
    raw bars (NaN without a price), `obs_status` the block's codes (`SessionInputs`), and
    `halted_full_day` `tradability_daily`'s flag, `None` without that table. `lot` is each
    instrument's `lot_size`, or the pack's where that is null (`assumptions` then says so,
    5.6.1), `minor_unit` and `currency` the market's. `actions(ts)` is the
    resolver over the market's corporate actions at instant `ts`, `None` the whole package;
    `delistings` its TDS 5.13 rows, a column's value by its name. `close_before` is each
    instrument's last valid raw close (above 0) of a session before `first`, and
    `close_before_session` that session's position: NaN and -1 without one."""

    market: str
    snapshot_id: str
    producer: str
    currency: str
    minor_unit: int
    calendar: tuple[dt.date, ...]
    ts_open: tuple[dt.datetime, ...]
    first: int
    instruments: tuple[str, ...]
    lot: npt.NDArray[np.int64]
    open_price: npt.NDArray[np.float64]
    close_price: npt.NDArray[np.float64]
    obs_status: npt.NDArray[np.int8]
    halted_full_day: npt.NDArray[np.bool_] | None
    actions: Callable[[dt.datetime | None], ResolvedActions]
    delistings: tuple[Mapping[str, Any], ...] = ()
    close_before: npt.NDArray[np.float64] | None = None
    close_before_session: npt.NDArray[np.int64] | None = None
    assumptions: tuple[str, ...] = ()  # the manifest's sentences about what the view took
    #: The bars read with a price of 0 or below, as `MarketBlock.no_price` names them (4.4).
    no_price: frozenset[tuple[str, str, str, int]] = frozenset()
    volume: npt.NDArray[np.float64] | None = None  # the raw bars' (`SessionInputs`)
    #: With `volume`, the raw volume and the block's state codes of the sessions just before
    #: `first`, as many as 5.6.6's ADV window reaches (fewer at the calendar's start): row k is
    #: calendar position `first - len(volume_before) + k`.
    volume_before: npt.NDArray[np.float64] | None = None
    status_before: npt.NDArray[np.int8] | None = None
    #: With `volume`, the bars' `open_auction_volume` where they hold the column (5.6.6);
    #: `None` where they do not.
    open_auction_volume: npt.NDArray[np.float64] | None = None
    #: 5.6.5's limit facts, each array one row per session (`SessionInputs.limits`'s rows);
    #: `None` without a limit rule. `no_limit`: (instruments, sessions) with a bar and no limit.
    price_limits: PriceLimits | None = None
    no_limit: tuple[int, int] = (0, 0)
    #: `SessionInputs.statutory_bps`, one per session: (sessions, instruments, `STATUTORY`).
    statutory_bps: npt.NDArray[np.float64] | None = None
    #: Each instrument's listing session, the calendar position of its `listed_on` where
    #: `listed_on_censored` is `false`; -1 where it is `true` or null, or off the calendar
    #: (5.6.5; TDS 5.1). `None`: no `instruments` table.
    listing_session: npt.NDArray[np.int64] | None = None


class EventSink(Protocol): ...


#: 6.6 blocking principle: (a) `block`, (b) `fail`; (c) `warning` and `notice` do not stop a run.
_Kind = Literal["block", "fail", "warning", "notice"]

#: 6.6 "Layer line": `{layer} — {tail}`, two layers written outside in (`data → your code`),
#: each with its own tail, joined the same way.
_LAYER = re.compile(
    r"(data|your code|config|engine bug)( → (data|your code|config|engine bug))*"
    r" — \S.*"
)


class NexusBTError(Exception):
    """The root of the 6.6 errors, warnings and notices; its text is the 6.6 shape.

    ```
    {ClassName} [{code}] in {user_file}:{line} {term_or_object}
      layer  {data | your code | config | engine bug} — {layer tail}
      what   ...
      where  ...
      why    ...
      fix    ...
      more   ...
    ```

    `kinds` is the 6.6 Kind column, the default first: only E20 has two (fail when funding,
    warning for `.to`). Which layer a code takes is `tests/errors/layers.toml`.
    """

    code: ClassVar[str] = ""
    kinds: ClassVar[tuple[_Kind, ...]] = ("fail",)

    def __init_subclass__(cls, code: str = "", kinds: tuple[_Kind, ...] = ("fail",)) -> None:
        super().__init_subclass__()
        cls.code, cls.kinds = code, kinds

    def __init__(
        self,
        *,
        what: str,
        where: str,
        why: str,
        fix: str,
        more: str,
        layer: str,
        at: str | None = None,
        subject: str | None = None,
        kind: _Kind | None = None,
    ) -> None:
        if not _LAYER.fullmatch(layer):
            raise ValueError(f"{type(self).__name__}: layer {layer!r} is not the 6.6 shape")
        parts = {"what": what, "where": where, "why": why, "fix": fix, "more": more}
        if empty := [name for name, text in parts.items() if not text.strip()]:
            raise ValueError(f"{type(self).__name__}: empty message part(s) {empty}")
        self.layer = layer
        if kind is not None and kind not in self.kinds:
            raise ValueError(f"{type(self).__name__} is {self.kinds}, not {kind!r}")
        self.kind: _Kind = kind or self.kinds[0]
        self.parts, self.at, self.subject = parts, at, subject
        header = f"{type(self).__name__} [{self.code}]"
        header += f" in {at}" if at else ""
        header += f" {subject}" if subject else ""
        lines = [header] + [
            f"  {name:<6} " + text.replace("\n", "\n" + " " * 9)
            for name, text in {"layer": layer, **parts}.items()
        ]
        super().__init__("\n".join(lines))

    @classmethod
    def example(cls) -> Self:
        """An instance with the 6.6 table's sample sentences, for documents and tests."""
        at, subject, what, where, why, fix, more = _EXAMPLES[cls.code]
        return cls(
            what=what,
            where=where,
            why=why,
            fix=fix,
            more=more,
            layer=_EXAMPLE_LAYERS[cls.code],
            at=at or None,
            subject=subject,
        )


# 6.6, in code order; kept as a table.
# fmt: off
class LookAheadError(NexusBTError, code="E1", kinds=("block",)): ...
class LabelLeakError(NexusBTError, code="E2", kinds=("block",)): ...
class SurvivorshipWarning(NexusBTError, code="E4", kinds=("warning",)): ...
class UnitError(NexusBTError, code="E5"): ...
class CoverageWarning(NexusBTError, code="E6", kinds=("warning",)): ...
class ColumnNameError(NexusBTError, AttributeError, code="E7"): ...
class WindowError(NexusBTError, code="E8"): ...
class SessionNotice(NexusBTError, code="E9", kinds=("notice",)): ...
class SegmentNotice(NexusBTError, code="E10", kinds=("notice",)): ...
class FillWarning(NexusBTError, code="E11", kinds=("warning",)): ...
class UnsupportedCorporateActionError(NexusBTError, code="E12"): ...
class AccountingDataError(NexusBTError, code="E13"): ...
# E14 `SnapshotError` is below the table: it carries `from_check`.
class ReplayError(NexusBTError, code="E15"): ...
class ConfigError(NexusBTError, code="E16"): ...
class TermDomainError(NexusBTError, code="E17"): ...
class CapabilityError(NexusBTError, code="E18"): ...
class DataAvailabilityError(NexusBTError, code="E19"): ...
class FxStaleError(NexusBTError, code="E20", kinds=("fail", "warning")): ...
class StatisticUnavailable(NexusBTError, code="E21", kinds=("notice",)): ...
class CostTableError(NexusBTError, code="E23"): ...
class ImpureFunctionWarning(NexusBTError, code="E24", kinds=("warning",)): ...
class StaleMarkWarning(NexusBTError, code="E25", kinds=("warning",)): ...
class IdempotencyNotice(NexusBTError, code="E26", kinds=("notice",)): ...
class TradabilityUnknownWarning(NexusBTError, code="E27", kinds=("warning",)): ...
class PayDateEstimatedWarning(NexusBTError, code="E28", kinds=("warning",)): ...
class FitLeakError(NexusBTError, code="E29", kinds=("block",)): ...
class DataProfileWarning(NexusBTError, code="E30", kinds=("warning",)): ...
class UntrustedRunError(NexusBTError, code="E31"): ...
class StartDependenceWarning(NexusBTError, code="E32", kinds=("warning",)): ...
class ReconcileMismatch(NexusBTError, code="E33", kinds=("notice",)): ...
class UnmaskedCrossSectionNotice(NexusBTError, code="E34", kinds=("notice",)): ...
class BookConflictError(NexusBTError, code="E35"): ...
class OrderSanityWarning(NexusBTError, code="E36", kinds=("warning",)): ...
class LotRoundingWarning(NexusBTError, code="E37", kinds=("warning",)): ...
class CollateralWarning(NexusBTError, code="E38", kinds=("warning",)): ...
class UnknownFilterNotice(NexusBTError, code="E39", kinds=("notice",)): ...
class ValidationNotice(NexusBTError, code="E40", kinds=("notice",)): ...
class BlockOutputError(NexusBTError, code="E41"): ...
class AccountNotEvaluatedNotice(NexusBTError, code="E42", kinds=("notice",)): ...
class SolverFallbackNotice(NexusBTError, code="E43", kinds=("notice",)): ...
class MLDeterminismWarning(NexusBTError, code="E44", kinds=("warning",)): ...
class SkippedWorkNotice(NexusBTError, code="E45", kinds=("notice",)): ...
class EngineBugError(NexusBTError, code="E46"): ...
class PretrainedLeakError(NexusBTError, code="E48"): ...
class PretrainedOverlapWarning(NexusBTError, code="E49", kinds=("warning",)): ...
class SelectionUndefinedError(NexusBTError, code="E50"): ...
# fmt: on


class SnapshotError(NexusBTError, code="E14"):
    @classmethod
    def from_check(
        cls,
        *,
        path: str,
        counts: Mapping[str, int],
        dataset: str,
        file: str,
        key: str,
        hint: str,
        snapshot_id: str,
        producer: str,
        column: str = "-",
        producer_hints: Mapping[str, str] | None = None,
    ) -> SnapshotError:
        """E14 from a failed check: `counts` is TDS code → errors, the first error's code first.

        `dataset`, `file`, `key` and `hint` are the first error's (TDS 11); `producer_hints` is
        `tds.json` `producer.hints`, and only its sentence for that first code is shown. A TDS
        finding names no column, so the layer tail shows `-` unless the caller knows it.
        """
        if not counts:
            raise ValueError("SnapshotError.from_check needs at least one TDS error code")
        first = next(iter(counts))
        sentence = (producer_hints or {}).get(first)
        return cls(
            what=f"snapshot check failed: {first} {hint}",
            where=f"dataset {dataset}, file {file}, key {key}",
            why="errors per code: " + ", ".join(f"{c} ({n})" for c, n in counts.items()),
            fix=(f"producer hint ({first}): {sentence}\n" if sentence else "")
            + f"tds check {path} --level full; nexusbt doctor --full",
            more=f"tds check {path} --level full; spec 4.4 and the TDS code table",
            layer=f"data — snapshot {snapshot_id} / {dataset} / column {column}"
            f" / producer {producer}",
        )


@cache
def _hints() -> list[dict[str, str]]:
    text = (resources.files(__name__) / "errors" / "hints.toml").read_text(encoding="utf-8")
    hints: list[dict[str, str]] = tomllib.loads(text)["hint"]
    return hints


def _note_user_exception(
    error: BaseException, function: Callable[..., object], *, instrument_id: str, date: str
) -> None:
    """6.6 "User function exceptions": add the `layer` and `fix` lines to `error` in place.

    The caller re-raises it with a bare `raise`, so its class and traceback stay the user's
    (R-42). The line is the last one of `function` (through a decorator or a partial) in the
    traceback, else the innermost; the fix is the first `errors/hints.toml` row the exception
    matches, else the general sentence (R4F-22). It never raises an error of its own.
    """
    user = inspect.unwrap(getattr(function, "func", function))
    code, name = getattr(user, "__code__", None), getattr(user, "__name__", type(user).__name__)
    at, tb = "", error.__traceback__
    while tb is not None:
        frame = tb.tb_frame.f_code
        at = f"{Path(frame.co_filename).name}:{tb.tb_lineno}" if code in (None, frame) else at
        tb = tb.tb_next
    names = {c.__name__ for c in type(error).__mro__}
    fixes = (
        h["fix"] for h in _hints() if h["type"] in names and h.get("contains", "") in str(error)
    )
    explain = f"nx.explain(strategy, '{instrument_id}', '{date}')"
    error.add_note(f"  layer  your code — {at} in {name}")
    error.add_note(f"  fix    {next(fixes, f'check {name} at {at}; reproduce with {explain}')}")


#: Code → (at, subject, what, where, why, fix, more), from the 6.6 "Message core" column.
# fmt: off
_EXAMPLES: dict[str, tuple[str, str, str, str, str, str, str]] = {
    "E1": ("strategy.py:8", "mom", "The value on 2020-03-02 changed when data after 2020-03-02 was removed", "term mom, instrument A1, 2020-03-02", "the term reads the future, so a backtest of it is not possible in real time", "use .shift(k) with k ≥ 1 or nx.ops.rolling(...) on a return or a ratio; for a price level, a built-in factor such as Returns(...) or @nx.factor(window=..., inputs=[Price.close]), which read the column on today's basis", "nx.explain(strategy, 'A1', '2020-03-02'); spec 6.5 truncation probe"),  # noqa: E501
    "E2": ("strategy.py:9", "fwd", "fwd is a forward-looking label", "the signal of Strategy 'value'", "a label is known only after the decision, so it cannot drive one", "remove it from the signal; test it with nx.evaluate(f, target=fwd)", "spec 5.3.11 (label ports)"),  # noqa: E501
    "E4": ("", "universe", "a fixed list of 40 securities is used from 2000-01-03 to 2024-12-30; 0 delisted included", "Strategy 'value', universe", "a list of names alive today hides the ones that failed", "nx.universe('KR') & ... .top(n) or index_members('KOSPI200'); keep with survivorship_ok='reason'", "spec 6.6 E4"),  # noqa: E501
    "E5": ("strategy.py:11", "value_traded", "value_traded is in local currency (KRW for KR, USD for US)", "rank across markets KR, US", "numbers in two currencies are not comparable", "remove across_markets=True, .to('USD'), or use a ratio", "nx.describe(Price.value_traded)"),  # noqa: E501
    "E6": ("", "screen", "the screen keeps 120 of 2400 names on 2020-03-02 (5%)", "NaN counts: Price.close 2100, Price.volume 180", "most of the universe is missing, so results describe a few names", "accept (coverage table recorded), or start=...", "nx.check(strategy); tds check snap --level full"),  # noqa: E501
    "E7": ("strategy.py:12", "Price.clsoe", "Price has no column 'clsoe'. Did you mean: close, close_tr?", "dataset Price", "Price's columns are fixed (spec 3.2)", "nx.describe(Price)", "spec 3.2 (dataset columns)"),  # noqa: E501
    "E8": ("strategy.py:14", "mom", "mom reads close[-253] but window=252", "factor mom, input close", "the row is outside the window the engine loads", "@nx.factor(window=253, ...)", "spec 3.3 and 5.3.7 (windows)"),  # noqa: E501
    "E9": ("", "start", "start 2020-01-01 is not a KR session; using 2020-01-02", "argument start", "runs begin on a session", "start='2020-01-02'", "spec 6.6 E9"),  # noqa: E501
    "E10": ("", "segment", "this run computes performance on segment 'test' (2020-01-02 → 2024-12-30); exposures in study: 3", "study 'value'", "each look at a held-out segment uses it up", "nx.preregister(...) before looking, if you want a recorded criterion", "spec 6.3a"),  # noqa: E501
    "E11": ("", "execution", "daily-bar fills for limit/stop orders are approximations", "[execution] order types", "the order of prices inside a day is not known", "the fill rules are in spec 5.6.4; use at='open' market orders to avoid", "spec 5.6.4"),  # noqa: E501
    "E12": ("", "A1", "A1 has a spinoff on 2020-03-02 while held (100 shares)", "instrument A1, 2020-03-02", "the engine cannot tell what the holding becomes", "[corporate_actions] unsupported = 'cash_at_adjustment' (recorded), or exclude the security from the universe before 2020-03-02", "spec 5.6.12; tds check snap --level full"),  # noqa: E501
    "E13": ("", "corporate_actions", "the snapshot lacks ratio_num/ratio_den for event 7", "table corporate_actions, key event_id=7, column ratio_num", "a decimal ratio cannot give exact share counts", "ask the producer for ratio_num/ratio_den, or use the default [corporate_actions] decimal_ratio = 'exclude_instrument', or 'literal' (recorded)", "spec 5.6.1; tds check snap --level full"),  # noqa: E501
    "E14": ("", "","snapshot check failed: TDS-A003 price_factor null while factor_method is not unavailable", "dataset corporate_actions, file corporate_actions/part-0.parquet, key event_id=7", "errors per code: TDS-A003 (3)", "tds check snap --level full; nexusbt doctor --full", "tds check snap --level full; spec 4.4 and the TDS code table"),  # noqa: E501
    "E15": ("", "run r1", "snapshot s1 is not available", "run r1", "a rerun needs the exact data it ran on", "nx.rerun(id, new_snapshot=True) creates a new run", "nx.runs(); tds check snap --level full"),  # noqa: E501
    "E16": ("", "", "[costs] profle = 'realistic' is not a key", "nexusbt.toml [costs] profle", "unknown keys would be silently ignored", "did you mean: profile?", "nx.config()"),  # noqa: E501
    "E17": ("strategy.py:15", "rel_mom", "rel_mom is a cross-market term and cannot feed a window", "term rel_mom", "a window over a cross-market value mixes calendars", "compute the window per market, then compare across markets", "spec 3.3 (terms)"),  # noqa: E501
    "E18": ("", "", "engine='event' is not available in v1", "argument engine", "the feature is outside v1", "use the default engine", "spec 6.6 E18 (features outside v1)"),  # noqa: E501
    "E19": ("", "", "the execution session 2020-03-03 for KR is not in snapshot s1 (complete through 2020-03-02)", "market KR, snapshot s1", "orders for a session the data has not reached would guess prices", "run again after the next data refresh", "nexusbt doctor; tds check snap --level full"),  # noqa: E501
    "E20": ("", "USDKRW", "latest USDKRW available at 2020-03-02 is 9 days old", "fx_rates USDKRW", "a stale rate misstates the cash needed", "[fx] max_stale_days_decision = 9 (recorded) or use a snapshot with newer fx_rates", "spec 5.1.5 and 3.11 [fx]; tds check snap --level full"),  # noqa: E501
    "E21": ("", "DSR", "DSR n/a (12 sessions)", "series returns of run r1 (T = 12, needs 30)", "the statistic needs more observations", "run longer than 30 sessions or add candidates to the study", "spec 6.3"),  # noqa: E501
    "E23": ("", "costs", "the cost table has no verified rows for (KR, 2001, sell, tax)", "costs/*.csv", "realistic costs need every component", "use bps(), or add verified rows to costs/*.csv", "spec 5.6.8"),  # noqa: E501
    "E24": ("strategy.py:20", "my_score", "my_score reads global 'weights'; the engine cannot check what it contains", "function my_score", "a hidden input breaks reruns and checks", "pass weights as nx.param(...)", "spec 3.7"),  # noqa: E501
    "E25": ("", "A1", "A1 is valued at a price 25 sessions old", "instrument A1, 2020-02-01 → 2020-03-02", "the mark may be far from a tradable price", "exclude A1 from the universe, or check trading_status for A1 with tds check (the mark is the last valid close, 5.6.3)", "spec 5.6.3; tds check snap --level full"),  # noqa: E501
    "E26": ("", "book b1", "orders for decision d1 already exist in book b1 (state version 4); showing them", "book b1", "the same orders must not be sent twice", "nothing to do; the existing batch is shown, not sent again", "spec 5.9.6"),  # noqa: E501
    "E27": ("", "fills", "14 fills with unknown tradability", "2020-01-02 → 2020-12-30", "the security may not have been tradable", "[execution] unknown_tradability='block' to see the sensitivity", "spec 5.6.5; tds check snap --level full"),  # noqa: E501
    "E28": ("", "dividends", "3 dividends used an estimated pay date", "corporate_actions, pay_date_status", "cash may arrive on another day", "check the dates marked estimated in pay_date_status", "spec 5.6.11; tds check snap --level full"),  # noqa: E501
    "E29": ("", "model", "model is fitted on 2019-01-02 → 2020-12-30 which overlaps test", "ml.factor model", "test labels would enter training", "set fit_segment='train' and embargo_sessions", "spec 6.3a"),  # noqa: E501
    "E30": ("", "F-15", "fallback F-15 used: price grid = currency minor unit", "dataset market_rules, market KR, 12 instruments", "a fallback changes what a term means", "[data] fallbacks='fail' to stop instead", "spec 4.5; tds check snap --level full"),  # noqa: E501
    "E31": ("", "run r1", "run r1 was created on another machine; its source/ will be executed", "run folder r1", "running code you did not read is unsafe", "nx.rerun(id, trust=True) after reading source/", "spec 5.9.3"),  # noqa: E501
    "E32": ("", "mom", "mom on 2020-03-02 changed when the run started 20 sessions earlier", "term mom", "the value depends on when the run began", "remove state carried across windows (globals, recursion)", "spec 6.5"),  # noqa: E501
    "E33": ("", "A1", "first difference on 2020-03-02 for A1 at stage fills: 100 vs 90", "book b1, 2020-03-02, A1, stage fills", "the book and the engine disagree", "check fills and cash flows; nexusbt reconcile --restate; if the snapshot is identical, nexusbt bugreport r1", "spec 5.9.7; tds check snap --level full"),  # noqa: E501
    "E34": ("strategy.py:16", "score", "score ranks over all listed equities, not the strategy universe", "the signal of Strategy 'value'", "ranks then depend on names the strategy never holds", "pass mask=universe (or ignore if intended)", "spec 6.5 check 10"),  # noqa: E501
    "E35": ("", "book b1", "book b1 is locked by pid 4242", "book b1", "two writers would corrupt the book", "wait for pid 4242 or create a new book", "spec 5.9.6"),  # noqa: E501
    "E36": ("", "order o1", "order o1 for A1: price jump (0.42 vs limit 0.30)", "order o1, A1, 2020-03-02", "the data may be wrong", "check the data for 2020-03-02; the order is shown, not blocked", "spec 5.9.6; tds check snap --level full"),  # noqa: E501
    "E37": ("", "rounding", "12 of 60 decisions leave >5% cash from share rounding (median 6%; 3 targets got 0 shares)", "Strategy 'value'", "the portfolio is not the one designed", "raise capital, lower n, or use max price filters", "spec 5.6.7"),  # noqa: E501
    "E38": ("", "shorting", "collateral short by 1000 USD on 4 sessions (max 2500)", "sleeve US", "new shorts and buys were blocked", "lower [shorting] max_gross or collateral_ratio; forced buy-ins are not modeled", "spec 5.6.7a"),  # noqa: E501
    "E39": ("", "listed", "60% of listed names are unknown for universe filter listed on 4 decisions (input NaN: close)", "universe filter listed", "unknown is neither in nor out", "make the fallback explicit: (listed).fillna(True) or .fillna(False)", "spec 5.4.1; tds check snap --level full"),  # noqa: E501
    "E40": ("", "cpcv", "cpcv has nothing to fit or select; all paths are identical, showing 1 path", "backtest(method='cpcv')", "with nothing to choose, every path gives the same result", "add grid= or an ml.factor, or use method='walk_forward'", "spec 6.3a"),  # noqa: E501
    "E41": ("strategy.py:30", "my_rule", "my_rule returned mult 1.5 for A1 on 2020-03-02; risk rules may only scale toward zero (0 ≤ m ≤ 1)", "risk rule my_rule, A1, 2020-03-02", "a multiplier above 1 would raise a position the sizer chose", "clip in your rule, or declare @nx.risk_rule(reads_account=True)", "spec 3.8 and 5.5.2"),  # noqa: E501
    "E42": ("", "drawdown_brake", "drawdown_brake: not evaluated (no account)", "screen, risk rule drawdown_brake", "the rule needs an account's history, and screen has none", "use --ledger BOOK or --as-backtest", "spec 5.5.2a"),  # noqa: E501
    "E43": ("", "erc", "erc did not converge on 3 of 60 decisions; inverse_vol used (reasons a/b/c: 2/1/0)", "sizer erc, 2020-01-02 → 2024-12-30", "the fallback sizes the portfolio another way", "raise lookback, add shrink=0.1, or use size.inverse_vol", "spec 5.5.1a; tds check snap --level full"),  # noqa: E501
    "E44": ("", "ml", "fits used 4 threads; rerun compares predictions with tolerance 1e-9", "[ml] threads", "parallel fits may differ in the last bits", "[ml] threads = 1 for bit-identical reruns", "spec 5.3.11"),  # noqa: E501
    "E45": ("", "market_rules", "skipped 1 dataset for reason optional_data_unread", "dataset market_rules", "work the run planned was not done", "see the reason code in skips.toml", "spec 6.6 (no silent failure); tds check snap --level full"),  # noqa: E501
    "E46": ("", "run r1", "this is a NexusBT bug, not your code or data", "run r1", "an engine invariant does not hold", "please report: nexusbt bugreport r1", "spec 6.6 E46"),  # noqa: E501
    "E48": ("strategy.py:25", "model", "model m1 was trained on data up to 2021-12-30; decision 2021-06-30 is before it", "ml.pretrained model m1", "the model has seen the period it would decide on", "start after 2022-01-14, or nx.ml.pretrained(..., allow_overlap=True) to mark instead of fail", "spec 5.3.11"),  # noqa: E501
    "E49": ("strategy.py:25", "model", "6 decisions use a pretrained model that saw their period", "ml.pretrained model m1", "results on those decisions are optimistic", "read the marked rows before trusting the result", "spec 5.3.11"),  # noqa: E501
    "E50": ("", "select", "select='calmar' is n/a for every candidate of fold 2 (no drawdown)", "backtest(method='walk_forward', select='calmar'), fold 2", "no candidate's criterion could be computed, so there is nothing to rank", "choose another select=, or a longer training window", "spec 6.3a and 5.7"),  # noqa: E501
}


def _data(dataset: str, column: str) -> str:
    return f"snapshot s1 / {dataset} / column {column} / producer synthetic"


_BUG = "please report: nexusbt bugreport r1"
#: Code → the example's `layer` line, the layer of `tests/errors/layers.toml` with its 6.6 tail.
_EXAMPLE_LAYERS: dict[str, str] = {
    "E1": "your code — strategy.py:8 in mom", "E2": "your code — strategy.py:9 in value",
    "E4": "your code — strategy.py:5 in value", "E5": "your code — strategy.py:11 in value",
    "E6": f"data — {_data('bars', 'close')}",
    "E7": "your code — strategy.py:12 in value", "E8": "your code — strategy.py:14 in mom",
    "E9": "config — argument start=2020-01-01", "E10": "config — argument segment='test'",
    "E11": "config — nexusbt.toml [execution] order = 'limit'",
    "E12": f"data — {_data('corporate_actions', 'kind')}",
    "E13": f"data — {_data('corporate_actions', 'ratio_num')}",
    "E14": f"data — {_data('corporate_actions', 'price_factor')}",
    "E15": f"data — {_data('tds.json', 'snapshot_id')}",
    "E16": "config — nexusbt.toml [costs] profle = 'realistic'",
    "E17": "your code — strategy.py:15 in rel_mom", "E18": "config — argument engine='event'",
    "E19": f"data — {_data('calendar_sessions', 'session_date')}",
    "E20": f"data — {_data('fx_rates', 'ts_available')}",
    "E21": "data — run r1 / series returns / T = 12 (needs 30)",
    "E23": "config — nexusbt.toml [costs] profile = 'realistic'",
    "E24": "your code — strategy.py:20 in my_score", "E25": f"data — {_data('bars', 'close')}",
    "E26": "config — argument book='b1'",
    "E27": f"data — {_data('tradability_daily', 'status_known')}",
    "E28": f"data — {_data('corporate_actions', 'pay_date_status')}",
    "E29": "your code — strategy.py:22 in model",
    "E30": f"data — {_data('market_rules', 'tick_size')}", "E31": "config — argument trust=False",
    "E32": "your code — strategy.py:7 in mom",
    "E33": f"data → engine bug — {_data('bars', 'close')} → {_BUG}",
    "E34": "your code — strategy.py:16 in score", "E35": "config — argument book='b1'",
    "E36": f"data — {_data('bars', 'close')}",
    "E37": "config — nexusbt.toml [defaults] capital = 10000000",
    "E38": "config — nexusbt.toml [shorting] max_gross = 1.0",
    "E39": f"data → your code — {_data('bars', 'close')} → strategy.py:6 in listed",
    "E40": "config — nexusbt.toml [validate] max_fits = 200",
    "E41": "your code — strategy.py:30 in my_rule (risk slot)",
    "E42": "config — argument ledger=None",
    "E43": f"data — {_data('bars', 'close')}", "E44": "config — nexusbt.toml [ml] threads = 4",
    "E45": f"data — {_data('market_rules', 'tick_size')}", "E46": f"engine bug — {_BUG}",
    "E48": "your code — strategy.py:25 in model", "E49": "your code — strategy.py:25 in model",
    "E50": "config — argument select=calmar",
}
# fmt: on
