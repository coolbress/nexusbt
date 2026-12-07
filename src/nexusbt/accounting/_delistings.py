"""A delisting at a session's start (spec 5.6.13, 5.6.3 (1)(d)): a held name's exit, observed
or valued by `[delisting] policy`, its holding removed for the terminal value, and the E18 of
the thin run for what T3.11 builds, a held cash merger (5.6.12)."""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from fractions import Fraction
from typing import Any, cast

import numpy as np
import pyarrow as pa

from nexusbt.accounting import _actions, _dividends, _journal, _ratios, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import (
    ID_COLUMN,
    AccountingDataError,
    ActionsAt,
    CapabilityError,
    DecimalRatioPolicy,
    HeldPath,
    Resolution,
    SessionInputs,
    TerminalBasis,
    TerminalRule,
    terminal_value,
)
from nexusbt.contracts._terminal import policy_source

#: The receivables table's `kind` of a delisting's terminal amount (4.6's codes end at 4).
TERMINAL_CASH = 5
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _exits(inputs: SessionInputs) -> list[tuple[int, int, Mapping[str, Any]]]:
    """Each delisting row of an instrument of the market block, with that instrument's position
    and the position of its terminal session x, the first on or after `exit_date` (5.6.13)."""
    if not inputs.delistings:
        return []
    if not inputs.calendar:
        raise AssertionError("a delisting row without the market's calendar")
    return [(inputs.instruments.index(row[ID_COLUMN]),
             bisect.bisect_left(inputs.calendar, row["exit_date"]), row)
            for row in inputs.delistings if row[ID_COLUMN] in inputs.instruments]  # fmt: skip


def leaving(inputs: SessionInputs) -> list[tuple[int, Mapping[str, Any]]]:
    """The instruments, by position, and rows whose terminal session is this one."""
    return [(i, row) for i, x, row in _exits(inputs) if x == inputs.session]


def stop_left(state: AccountState, inputs: SessionInputs) -> None:
    """Stops where a name whose terminal session has passed is held, or has an order due with
    quantity to fill, as a share event applied late may make. One a decision made since is
    `REJECTED(no_instrument)` by the loop when it is due, before this is read."""
    for i, x, _ in _exits(inputs):
        due = state.order_eligible_from_session <= inputs.session
        live = state.order_remaining_qty[(state.order_instrument_idx == i) & due].any()
        if x < inputs.session and (state.qty[i] or live):
            raise NotImplementedError("a holding or a live order of a name after its terminal"
                                      " session")  # fmt: skip


def not_built(inputs: SessionInputs, table: str, event: str, instrument_id: str, what: str,
              why: str, clause: str, ticket: str | None = "T3.11") -> CapabilityError:  # fmt: skip
    """M1b's E18 for what is not built on a held name, `event` a row or a chain of `table`;
    `ticket` the one that builds it, None for a stop that may outlive this one (#1084
    Decisions, 10)."""
    day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
    return CapabilityError(
        what=f"{what} is not built yet",
        where=f"{table}, on {event} of {instrument_id}, read at the session of {day}",
        why=why,
        fix=f"end the run before {day}",
        more=f"spec {clause} and 6.6 E18" + (f"; ticket {ticket}" if ticket else ""),
        layer=f"config — {table} {event}",
    )


def _booked(inputs: SessionInputs, i: int, r: Resolution, effective: dt.datetime) -> int:
    """What 5.6.11 booked for distribution `r`, in minor units: its amount on the holding at
    the start of its ex-date's session, by the booking's own rounding. A version that changed
    since has already stopped the run where the name was held (5.3.3a (7))."""
    held_at = sorted((n, ts, qty) for n, ts, qty in inputs.held_at_starts)
    ex = next((k for k, (_, ts, _) in enumerate(held_at) if ts >= effective), 0)
    if ex == 0 or held_at[ex - 1][0] != held_at[ex][0] - 1:
        raise NotImplementedError("a held delisting without the holding at the start of a"
                                  " distribution's ex-date session")  # fmt: skip
    cash = r.effects.cash_per_share
    if cash is None:
        raise AssertionError(f"{r.chain_id}: a distribution with its terms out has no amount")
    return _dividends._amount(int(held_at[ex][2][i]), cash, inputs.minor_unit)


def held_path(inputs: SessionInputs, i: int, row: Mapping[str, Any],
              policy: DecimalRatioPolicy) -> tuple[HeldPath, bool]:  # fmt: skip
    """What `terminal_value` reads of instrument `i`'s path at the start of x, this session
    (5.6.13), and whether a cash distribution went ex after `last_trading_date` and before x.
    From after the session of `ref_date` until before x: `unit_factor`, 1 over the share
    events' exact ratios, and `cash_factor`, the distributions' price factors, the stale
    price's (5.6.3 (6)), NaN where one has none. `booked`: the distributions after
    `last_trading_date`; one whose amount is not public by now stops (#917 Decisions, 3), as
    do one ex by that date (5) and one ex at x (6). For
    a name with a share event or a distribution, reading which those are takes the sessions'
    starts. It stops on what these or this ticket do not cover, and on a share event still
    waiting for its terms, however long ago it took effect."""
    now, before = inputs.actions, inputs.before
    if now is None or before is None:
        raise AssertionError("a held delisting without the resolver at the session's start")
    mine = [(r, r.ts_effective) for r in now.actions.chains.values()
            if r.instrument_id == inputs.instruments[i] and r.effective
            and r.ts_effective is not None and r.ts_effective <= now.ts_open
            and (r.kind in _ratios.SPLIT_TYPE or r.kind in _actions.CASH_KINDS)]  # fmt: skip
    if any(r.kind in _ratios.SPLIT_TYPE and r.terms_pending for r, _ in mine):
        raise NotImplementedError("a held delisting with a share event waiting for its terms")
    if not mine:
        return HeldPath(now.ts_open), False
    ref_date, last_date = row["ref_date"], row["last_trading_date"]
    paid = any(r.kind in _actions.CASH_KINDS for r, _ in mine)
    if paid and ref_date > last_date:  # 5.6.13 (a) subtracts those after it
        raise NotImplementedError("a cash distribution of a delisting whose ref_date is after"
                                  " its last_trading_date")  # fmt: skip
    starts = {n: ts for n, ts, _ in inputs.held_at_starts}
    starts |= {inputs.session - 1: before.ts_open, inputs.session: now.ts_open}

    def start_of(date: dt.date, what: str) -> dt.datetime:
        found = starts.get(bisect.bisect_right(inputs.calendar, date) - 1)
        if found is None:
            raise NotImplementedError(f"a held delisting without the start of its {what}"
                                      " session: which events took effect since")  # fmt: skip
        return found

    since = start_of(ref_date, "reference")
    ended = start_of(last_date, "last trading") if paid else since
    ratio, factors, booked = Fraction(1), [], 0
    distributed: list[dt.datetime] = []
    late: list[dt.datetime] = []  # when a share event applied late got its terms
    for r, effective in mine:
        if r.kind in _ratios.SPLIT_TYPE and r.ts_terms is not None and r.ts_terms > effective:
            late.append(r.ts_terms)
        if effective <= since:  # `ref_price` is in its terms already
            continue
        if effective > before.ts_open:  # "until before x"
            event = "distribution" if r.kind in _actions.CASH_KINDS else "share event"
            raise NotImplementedError(f"a {event} that takes effect in a terminal session")
        if r.kind in _actions.CASH_KINDS:
            if effective <= ended:  # no basis says `ret_observed` holds it (#917 Decisions, 5)
                raise NotImplementedError("a cash distribution after a delisting's reference date"
                                          " and by its last trading date")  # fmt: skip
            if r.terms_pending:
                raise NotImplementedError("a distribution after a delisting's last trading date"
                                          " whose amount is not published by its terminal"
                                          " session")  # fmt: skip
            factor = r.effects.price_factor
            if r.affects != "none":  # in no cumulative factor, as the stale price reads it (5.3.3)
                factors.append(math.nan if factor is None else factor)
            distributed.append(effective)
            booked += _booked(inputs, i, r, effective)
            continue
        exact = _actions.exact_ratio(r, policy)
        if exact is None or r.effects.cash_per_share is not None:
            raise NotImplementedError(f"a {r.kind} with cash or without an exact ratio after a"
                                      " delisting's reference date")  # fmt: skip
        ratio *= exact
    if distributed and any(terms > ended for terms in late):  # the shares booked on: not read
        raise NotImplementedError("a delisting with a distribution after its last trading date"
                                  " and a share event applied late since")  # fmt: skip
    path = HeldPath(now.ts_open, float(1 / ratio), math.prod(sorted(factors), start=1.0),
                    booked / 10**inputs.minor_unit)  # fmt: skip
    return path, bool(distributed)


def _removed(state: AccountState, i: int) -> AccountState:
    """`state` with nothing of instrument `i` held: the cells of one that never was."""
    gone: dict[str, Any] = {"qty": 0, "sellable_qty": 0, "locked_until_session": -1,
                            "avg_cost": np.nan, "high_water_close": np.nan,
                            "opened_session": -1}  # fmt: skip
    columns = {name: getattr(state, name).copy() for name in gone}
    for name, value in gone.items():
        columns[name][i] = value
    return dataclasses.replace(state, **columns)


def settle(state: AccountState, inputs: SessionInputs, i: int, row: Mapping[str, Any],
           rule: TerminalRule, decimal_ratio: DecimalRatioPolicy) -> AccountState:  # fmt: skip
    """Instrument `i` at the start of its terminal session, its orders cancelled. Held with an
    observed exit value: the holding is removed, and 5.6.13's `terminal_value` of it is a
    receivable, its pay session the later of this one and the pay date's; where that is this
    one, it is paid here, in (d), and is cash (5.6.3 (1); #916 Decisions, 5). An amount not
    public by this start is an entitlement of unknown amount, which `publish` books when it is
    (G-42). The distributions after `last_trading_date` stay as booked at
    their ex-dates, and an inclusive amount, those subtracted, is not cut even below 0
    (basis (a)); with them and no inclusion flag it stops, (d) being T3.22's. A held exit
    that was not observed takes the value `[delisting] policy` gives, basis (c), known from
    x (#1084), and the `zipline` preset's `last_price` settles every held exit at its last
    price and needs no inclusion flag (#924 Decisions, 2, 3)."""
    held = int(state.qty[i])
    if held == 0:
        return state
    if held < 0:
        raise not_built(inputs, "delistings", f"delisting {row['delisting_id']}",
                        inputs.instruments[i], "a held delisting of a short holding",
                        "a short owes the terminal amount, an obligation at an exit the engine"
                        " does not book yet", "5.6.13", ticket=None)  # fmt: skip
    if (event := row.get("handled_by_event_id")) is not None:  # TDS 5.13: no terminal value
        key, name = row.get("delisting_id"), inputs.instruments[i]  # its merger ended none
        raise AccountingDataError(
            what=f"delisting {key}: handled by corporate action {event}, but {name} is still"
                 " held at its exit",
            where=f"table delistings, key delisting_id={key}, column handled_by_event_id",
            why="an exit a corporate action handles takes no terminal value, and that action"
                " took no effect on the holding by then (5.6.12, TDS 5.13)",
            fix=f"ask the producer for corporate action {event}, effective by the exit, or"
                " for the row without handled_by_event_id",
            more="spec 5.6.12; TDS 5.13; 6.6 E13",
            layer="data — delistings / column handled_by_event_id", subject="delistings",
        )  # fmt: skip
    # (c), a policy's value, reads no inclusion flag: `last_price`'s and an exit not observed
    reads_flag = row["exit_value_status"] == "observed" and rule.policy != "last_price"
    if not (math.isfinite(row["ref_price"]) and row["ref_price"] > 0):
        raise NotImplementedError(f"a delisting whose ref_price is {row['ref_price']}")
    path, distributed = held_path(inputs, i, row, decimal_ratio)
    if distributed and row.get("ret_observed_includes_distributions") is None and reads_flag:
        raise NotImplementedError("a delisting with a distribution after its last trading date"
                                  " and no inclusion flag: T3.22")  # fmt: skip
    # an amount public after x's start is read as of then, for `nav_economic` alone (INV-01)
    known = terminal_value(held, path, row, rule, path.ends)[1]
    amount, _, basis = terminal_value(held, path, row, rule, max(known, path.ends))
    if amount is None:
        raise AssertionError("a terminal amount not known at the instant it is public")
    # the observed total, before basis (a) subtracts what was booked, is not below 0
    total = amount + (path.booked if basis is TerminalBasis.OBSERVED_INCLUSIVE else 0.0)
    if not (math.isfinite(amount) and total >= 0):
        raise NotImplementedError(f"a long holding's terminal amount of {amount}")
    minor = _state.round_minor(np.array([amount * 10.0**inputs.minor_unit]))
    micros, chain = (known - _EPOCH) // dt.timedelta(microseconds=1), str(row["delisting_id"])
    public = known <= path.ends
    # one `terminal_entitlement` row, the holding gone in its `qty_delta` (5.9.1's table)
    state, row_at = _journal.note(
        _removed(state, i), "terminal_entitlement", chain, session=inputs.session,
        instrument_idx=i, amount_minor=int(minor[0]), unrounded=amount * 10.0**inputs.minor_unit,
        qty_delta=-held, ts_known=micros if public else -1)  # fmt: skip
    if not public:  # 5.6.13: an entitlement of unknown amount until `known` (G-42)
        state = _actions.add_row(state, "entitlement", instrument_idx=i, qty=held,
                                 ts_terms_expected=micros, amount_minor=minor[0])  # fmt: skip
        ids = state.entitlement_event_chain_id
        ids = pa.concat_arrays([ids, pa.array([chain], ids.type)])
        return dataclasses.replace(state, entitlement_event_chain_id=ids)
    state = _owed(state, inputs, i, row, int(minor[0]), micros, row_at)
    return _actions.pay(state, inputs.session)  # (c) has passed: nothing else is due


def _owed(state: AccountState, inputs: SessionInputs, i: int, row: Mapping[str, Any],
          minor: int, micros: int, row_at: int,
          estimated: bool = False) -> AccountState:  # fmt: skip
    """The terminal amount `minor` of row `row`, known at `micros`, a receivable from this
    session, paid at the later of it and the pay date's session (5.6.13); `estimated` where
    that date is (6.6 E28)."""
    pay_date = row.get("pay_date")
    paid = 0 if pay_date is None else bisect.bisect_left(inputs.calendar, pay_date)
    return _actions.add_row(state, "receivable", kind=TERMINAL_CASH, instrument_idx=i,
                            amount_minor=minor, pay_session=max(paid, inputs.session),
                            estimated=estimated, ts_known=micros, journal_row=row_at)  # fmt: skip


def merge_for_cash(state: AccountState, inputs: SessionInputs, i: int, chain: str,
                   r: Resolution) -> AccountState:  # fmt: skip
    """5.6.12, a `cash_merger` booked at this session's start on a long holding of `i`, the
    holding at its effective start: the holding removed and its consideration
    `q x cash_per_share` one `terminal_entitlement` row (5.9.1's table), a receivable paid at
    the later of this session and the pay date's, so at (c) of this one without a later pay
    date, as a delisting's terminal amount is (5.6.13)."""
    return merger_cash(_removed(state, i), inputs, i, chain, r, int(state.qty[i]))


def merger_cash(state: AccountState, inputs: SessionInputs, i: int, chain: str,
                r: Resolution, held: int) -> AccountState:  # fmt: skip
    """Merger `r`'s cash `held x cash_per_share` on `held` shares of `i`, which leave: a
    `terminal_entitlement` row whose `qty_delta` is `-held`, and its receivable (5.6.12,
    5.9.1; #1084 Decisions, 14). No `cash_per_share`: E13, no amount assumed (5.6.1;
    Decisions, 9); cash in another currency than the sleeve's: E18."""
    effects, name, merger = r.effects, inputs.instruments[i], str(r.kind).replace("_", " ")
    what = "consideration" if r.kind == "cash_merger" else "cash"
    if effects.cash_per_share is None:  # 5.6.1: a missing cash_per_share stays E13 (Decisions, 9)
        day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
        raise AccountingDataError(
            what=f"{r.kind} {chain} of {name}: cash_per_share is null on a held name",
            where=f"table corporate_actions, key event_id={r.event_id}, column cash_per_share",
            why=f"a held {merger}'s {what} is q x cash_per_share, and the engine"
                " assumes no amount for it (5.6.1, 5.6.12)",
            fix=f"ask the producer for cash_per_share, or end the run before {day}",
            more="spec 5.6.1 and 5.6.12; 6.6 E13",
            layer="data — corporate_actions / column cash_per_share", subject="corporate_actions",
        )  # fmt: skip
    if effects.currency is not None and effects.currency != inputs.currency:
        raise not_built(inputs, "corporate_actions", f"{r.kind} {chain}", name,
                        f"a held {merger} paid in {effects.currency}, not {inputs.currency},",
                        "its cash would be booked in the sleeve's currency without a rate",
                        "5.6.12", ticket=None)  # fmt: skip
    unrounded = held * effects.cash_per_share * 10.0**inputs.minor_unit
    minor = int(_state.round_minor(np.array([unrounded]))[0])
    opened = cast("ActionsAt", inputs.actions).ts_open  # the merger is the resolver's
    micros = (opened - _EPOCH) // dt.timedelta(microseconds=1)
    state, row_at = _journal.note(
        state, "terminal_entitlement", chain, session=inputs.session,
        instrument_idx=i, amount_minor=minor, unrounded=unrounded, qty_delta=-held,
        ts_known=micros)  # fmt: skip
    row = {"pay_date": effects.pay_date}
    return _owed(state, inputs, i, row, minor, micros, row_at,
                 estimated=effects.pay_date_status == "estimated")  # fmt: skip


def terminal(state: AccountState) -> _state.Flags:
    """Which entitlements are a delisting's terminal amount: those with the instant their
    amount is public (`ts_terms_expected`), which a dividend's does not have (-1)."""
    flags: _state.Flags = state.entitlement_ts_terms_expected >= 0
    return flags


def publish(state: AccountState, inputs: SessionInputs) -> AccountState:
    """5.6.3 (1)(b) for the terminal amounts (5.6.13 "When the amount is known"): each whose
    amount is public by this session's start, that instant included, becomes a receivable of
    the amount `settle` read, a `terminal_receivable` row (5.9.1), paid at the later of this
    session and its pay date's."""
    due = terminal(state)
    if not due.any():
        return state
    if inputs.actions is None:
        raise AssertionError("a terminal entitlement without the session's start")
    opened = (inputs.actions.ts_open - _EPOCH) // dt.timedelta(microseconds=1)
    due &= state.entitlement_ts_terms_expected <= opened
    rows = {str(r["delisting_id"]): r for r in inputs.delistings}
    ids = state.entitlement_event_chain_id.to_pylist()
    for k in np.flatnonzero(due).tolist():
        i, minor = int(state.entitlement_instrument_idx[k]), int(state.entitlement_amount_minor[k])
        micros = int(state.entitlement_ts_terms_expected[k])
        state, row_at = _journal.note(state, "terminal_receivable", ids[k],
                                      session=inputs.session, instrument_idx=i,
                                      amount_minor=minor, unrounded=float(minor),
                                      ts_known=micros)  # fmt: skip
        state = _owed(state, inputs, i, rows[ids[k]], minor, micros, row_at)
    kept = {f.name: getattr(state, f.name) for f in dataclasses.fields(state)
            if f.name.startswith("entitlement_")}  # fmt: skip
    kept = {name: column.filter(pa.array(~due)) if name.endswith("_id") else column[~due]
            for name, column in kept.items()}  # fmt: skip
    return dataclasses.replace(state, **kept)


def policy_sources(state: AccountState, rows: Iterable[Mapping[str, Any]],
                   rule: TerminalRule) -> tuple[Counter[str], Counter[str]]:  # fmt: skip
    """The held exits this run valued by a rule (5.6.13): how many by each policy id, the
    engine's `engine_assumption` among them (#1084 Decisions, 3), and how many took each end
    the engine assumed, `ret_lo` or `ret_hi` (Decisions, 2). One per `terminal_entitlement`."""
    by_id = {str(r["delisting_id"]): r for r in rows}
    settled = state.journal_kind == _journal.KINDS.index("terminal_entitlement")
    ids, ends = Counter[str](), Counter[str]()
    for chain in state.journal_event_chain_id.filter(pa.array(settled)).to_pylist():
        if chain not in by_id:  # a cash merger's consideration (5.6.12): no rule's value
            continue
        named, end = policy_source(by_id[chain], rule)
        ids.update([named] if named is not None else [])
        ends.update([end] if end is not None else [])
    return ids, ends
