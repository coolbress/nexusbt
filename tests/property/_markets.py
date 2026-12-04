"""Random markets for P-NAV, P-BRIDGE and P-QTY (spec 8.3; #922): a few names through the
session loop with random targets, halts, splits and cash dividends, and what the account must
hold after each session, worked out here from the events' terms and the fills alone.

At most one event of a name a session, a split's terms known before the run, and no change to
a version: the other cases are not built yet (T3.9b to T3.11) and stop the run.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from fractions import Fraction
from typing import Any

import numpy as np
import pyarrow as pa
from hypothesis import assume
from hypothesis import strategies as st

import nexusbt.contracts as c
from nexusbt.accounting import AccountState
from nexusbt.execution import SimConfig, SimResult, simulate
from nexusbt_tds.actions import resolve

NAMES = ("X", "Y", "Z")
N = 8  # sessions
DAYS = tuple(dt.date(2020, 1, d) for d in (2, 3, 6, 7, 8, 9, 10, 13))
OPEN = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)
HALT = 1  # `obs_status` (`SessionInputs`)

SPLIT = st.tuples(st.just("split"), st.sampled_from([(2, 1), (3, 1), (5, 4), (1, 2), (1, 3)]))
#: A cash distribution: percent of the first price a share, the sessions from the ex-date to
#: its amount's publication (0: known before the run), and from there to the pay date.
PAID = st.tuples(st.sampled_from(["cash_dividend", "special_dividend", "return_of_capital"]),
                 st.tuples(st.integers(1, 15), st.sampled_from([0, 1, 3]),
                           st.integers(0, 2)))  # fmt: skip
CELL = st.fixed_dictionaries({
    "open": st.integers(500, 2_000), "close": st.integers(500, 2_000),  # in cents
    "halted": st.sampled_from([False, False, False, True]),
    "event": st.one_of(st.none(), st.none(), st.none(), SPLIT, PAID),
    "weight": st.integers(0, 10),
})  # fmt: skip


@dataclasses.dataclass(frozen=True)
class Drawn:
    cells: list[list[dict[str, Any]]]  # by session, then name
    cash: int  # the run's funding, in cents
    tif: str
    max_age: int | None


MARKET = st.builds(
    Drawn,
    cells=st.lists(st.lists(CELL, min_size=len(NAMES), max_size=len(NAMES)),
                   min_size=N, max_size=N),
    cash=st.integers(1_000, 10_000_000),
    tif=st.sampled_from(["gtc", "gtc", "day"]),
    max_age=st.sampled_from([None, 1, 2, 20]),
)  # fmt: skip


def cents(amount: float) -> int:
    """Half up, a half going away from zero, with 5.6.1's tolerance."""
    return int(math.copysign(math.floor(abs(amount) + 0.5 + 1e-6), amount))


def _events(drawn: Drawn) -> list[dict[str, Any]]:
    """The `corporate_actions` rows, none at session 0."""
    rows = []
    for n in range(1, N):
        for j, name in enumerate(NAMES):
            if (found := drawn.cells[n][j]["event"]) is None:
                continue
            kind, terms = found
            row = {"event_id": f"E{n}{name}", "instrument_id": name, "kind": kind,
                   "ts_effective": OPEN[n], "ts_announced": OPEN[0],
                   "ts_terms_available": OPEN[0], "status": "effective", "revision_of": None,
                   "cash_per_share": None, "pay_date": None, "ratio_num": None,
                   "ratio_den": None}  # fmt: skip
            if kind == "split":
                num, den = terms
                row |= {"ratio_num": num, "ratio_den": den, "price_factor": den / num}
            else:
                percent, late, wait = terms
                paid = drawn.cells[0][j]["close"] / 100 * percent / 100
                row |= {"cash_per_share": paid, "price_factor": 1 - percent / 100,
                        "pay_date": DAYS[min(n + wait, N - 1)],
                        "ts_terms_available": OPEN[min(n + late, N - 1)] if late else OPEN[0],
                        "_published": min(n + late, N - 1) if late else 0,
                        "_paid": min(n + wait, N - 1)}  # fmt: skip
            rows.append(row | {"_session": n})
    return rows


def _no_price(drawn: Drawn, rows: list[dict[str, Any]]) -> bool:
    """#917 Decisions, 8: a split after a halt with, since the name's last close, a
    distribution whose amount is not out yet; its fraction has no price."""
    for split in (r for r in rows if r["kind"] == "split"):
        n, j = split["_session"], NAMES.index(split["instrument_id"])
        since = max(s for s in range(n) if not (s and drawn.cells[s][j]["halted"]))
        if any(r["kind"] != "split" and r["instrument_id"] == split["instrument_id"]
               and since < r["_session"] < n < r["_published"] for r in rows):  # fmt: skip
            return True
    return False


def run(drawn: Drawn) -> tuple[c.MarketView, SimResult, AccountState, list[dict[str, Any]]]:
    """The market, its run of the loop, the account at its start and the events' rows."""
    rows = _events(drawn)
    public = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    table = pa.Table.from_pylist(public) if public else None

    def actions(ts: dt.datetime | None) -> c.ResolvedActions:
        chains = {} if table is None else resolve(table, ts).chains
        return c.ResolvedActions(chains)

    def prices(key: str) -> Any:
        # every name trades at session 0, so that each has a valuation price
        return np.array([[np.nan if n and cell["halted"] else cell[key] / 100 for cell in row]
                         for n, row in enumerate(drawn.cells)])  # fmt: skip

    status = [[HALT if n and cell["halted"] else 0 for cell in row]
              for n, row in enumerate(drawn.cells)]  # fmt: skip
    view = c.MarketView(
        market="US", snapshot_id="s", producer="p", currency="USD", minor_unit=2, calendar=DAYS,
        ts_open=OPEN, first=0, instruments=NAMES, lot=np.ones(len(NAMES), np.int64),
        open_price=prices("open"), close_price=prices("close"),
        obs_status=np.array(status, np.int8), halted_full_day=None, actions=actions,
    )  # fmt: skip
    ids = [f"US:{day:%Y%m%d}:US_close" for day in DAYS]
    weights = []
    for day, row in zip(DAYS, drawn.cells, strict=True):
        total = max(sum(cell["weight"] for cell in row), 10)  # at most 1 in all
        weights += [{"session_date": day, "instrument_id": name, "final_weight": w / total}
                    for name, cell in zip(NAMES, row, strict=True)
                    if (w := cell["weight"])]  # fmt: skip
    schema = pa.schema([("session_date", pa.date32()), ("instrument_id", pa.string()),
                        ("final_weight", pa.float64())])  # fmt: skip
    targets = c.TargetFrame(pa.Table.from_pylist(weights, schema=schema),
                            pa.table({"decision_id": ids}))  # fmt: skip
    initial = AccountState.start(len(NAMES), drawn.cash)
    config = SimConfig(tif=drawn.tif, max_age_sessions=drawn.max_age)
    try:
        result = simulate(targets, view, config, initial, object())  # no event reaches it yet
    except NotImplementedError as stop:
        # the one stop these markets may draw; any other, or this one elsewhere, fails the test
        assume(not ("without a previous raw close" in str(stop) and _no_price(drawn, rows)))
        raise
    return view, result, initial, rows


@dataclasses.dataclass
class Expected:
    """What one session must leave, in cents."""

    qty: list[int]
    cash: int
    positions: int
    owed: int  # distributions gone ex and not yet paid
    booked: list[tuple[int, float]]  # the day's `distributions`: (cents, before rounding)
    fills: int  # the day's fills' cash

    @property
    def nav(self) -> int:
        return self.cash + self.positions + self.owed


def expected(drawn: Drawn, result: SimResult, rows: list[dict[str, Any]]) -> list[Expected]:
    """Each session's account from the events' terms and the loop's fills (their quantity and
    price): nothing else of the loop's is read."""
    on = {(r["_session"], r["instrument_id"]): r for r in rows}
    qty, cash = [0] * len(NAMES), drawn.cash
    last = [(0, drawn.cells[0][j]["close"] / 100) for j in range(len(NAMES))]  # session, close
    waiting: list[tuple[int, int]] = []  # (the session it is paid in, cents)

    def price(j: int, at: int, upto: int) -> float:
        """The last valid close times the factors of the events since, through session `upto`,
        as known at session `at`'s start (5.6.3 (6), 5.6.10 `prev_close_raw`)."""
        since, close = last[j]
        factors = [r["price_factor"] for r in rows
                   if r["instrument_id"] == NAMES[j] and since < r["_session"] <= upto
                   and r.get("_published", 0) <= at]  # fmt: skip
        return float(close * math.prod(sorted(factors)))

    found = []
    for n, step in zip(result.sessions, result.steps, strict=True):
        booked: list[tuple[int, float]] = []
        for j, name in enumerate(NAMES):
            row, held = on.get((n, name)), qty[j]
            if row is None or not held:
                continue
            if row["kind"] == "split":
                ratio = Fraction(row["ratio_num"], row["ratio_den"])
                qty[j] = math.floor(held * ratio)
                if fraction := held * ratio % 1:
                    raw = float(fraction / ratio) * price(j, n, n - 1) * 100
                    cash += cents(raw)
                    booked.append((cents(raw), raw))
            else:
                raw = held * row["cash_per_share"] * 100
                amount = cents(raw)
                # an amount published late is written as the whole cents it turned out to be
                booked.append((amount, float(amount) if row["_published"] > n else raw))
                waiting.append((max(row["_paid"], row["_published"]), amount))
        cash += sum(amount for at, amount in waiting if at <= n)
        waiting = [(at, amount) for at, amount in waiting if at > n]
        fills = 0
        for _, event in step.events:
            if event.kind != "fill":
                continue
            order = event.order_seq
            j = int(step.state.order_instrument_idx[order])
            buy = int(step.state.order_side[order]) == 0  # `Side.BUY`
            money = cents(event.qty * float(event.price) * 100)
            qty[j] += event.qty if buy else -event.qty
            fills += -money if buy else money
        cash += fills
        for j in range(len(NAMES)):
            if not (n and drawn.cells[n][j]["halted"]):
                last[j] = (n, drawn.cells[n][j]["close"] / 100)
        positions = sum(cents(q * price(j, n, n) * 100) for j, q in enumerate(qty) if q)
        owed = sum(amount for _, amount in waiting)
        found.append(Expected(list(qty), cash, positions, owed, booked, fills))
    return found
