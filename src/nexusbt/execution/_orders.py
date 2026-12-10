"""The order table's codes, its life statuses and its quantity accounting (spec 5.6.2).

Three things kept apart: the life status, the trigger state and the four quantities. Each
function takes the account state, whose `order_*` columns are the table (5.6.1), and returns a
new state with the event it made; an order is named by its row. A transition outside 5.6.2's
list, or quantities that break INV-18, is an `AssertionError`: an engine bug, not a user's.
"""

from __future__ import annotations

import dataclasses
from enum import IntEnum
from fractions import Fraction
from typing import Any

import numpy as np

from nexusbt.accounting import AccountState

Status = IntEnum(
    "Status", "NEW ACCEPTED TRIGGERED PARTIALLY_FILLED FILLED CANCELLED EXPIRED REJECTED", start=0
)
Purpose = IntEnum("Purpose", "REBALANCE EXIT", start=0)
Side = IntEnum("Side", "BUY SELL SELL_SHORT BUY_TO_COVER", start=0)
OrderType = IntEnum("OrderType", "MARKET LIMIT STOP STOP_LIMIT", start=0)
At = IntEnum("At", "OPEN CLOSE", start=0)
Tif = IntEnum("Tif", "DAY GTC", start=0)
TriggerState = IntEnum("TriggerState", "UNTRIGGERED TRIGGERED", start=0)

_LIVE = "PARTIALLY_FILLED FILLED CANCELLED EXPIRED"
#: 5.6.2 "Allowed transitions"; the four end statuses have none.
TRANSITIONS: dict[Status, frozenset[Status]] = {
    Status[a]: frozenset(Status[b] for b in to.split())
    for a, to in {"NEW": "ACCEPTED CANCELLED REJECTED", "ACCEPTED": f"TRIGGERED {_LIVE}",
                  "TRIGGERED": _LIVE, "PARTIALLY_FILLED": _LIVE, "FILLED": "", "CANCELLED": "",
                  "EXPIRED": "", "REJECTED": ""}.items()
}  # fmt: skip
#: 5.6.2 "Why an order did not fill": the one home of these names.
_REASONS = (
    "halted missing_bar close_not_positive no_trade no_open no_range price_not_reached"
    " not_triggered adverse_side limit_up limit_down tradability_unknown_blocked short_ban"
    " capacity_unknown capacity not_sellable closing_leg_pending collateral insufficient_cash"
    " over_cover exit_resized split_fraction override replaced superseded position_closed oco"
    " delisted merged ca_unverified_exit decide_cancelled ruined margin_call day_end max_age"
    " lot_zero no_instrument price_not_positive small band band_entry"
)
REASONS = frozenset(_REASONS.split())
#: What `add` takes: an order's own cells. Its status and quantities are `add`'s and the
#: functions' below.
_NEEDED = {"instrument_idx", "side", "requested_qty", "decision_price", "eligible_from_session"}
_CHOSEN = {"purpose", "type", "at", "tif", "limit_price", "stop_price", "max_age_sessions",
           "oco_group", "decision_id_idx"}  # fmt: skip
NO_ORDER = -1  # the `order_seq` of a decision's event, which no order has


@dataclasses.dataclass(frozen=True, slots=True)
class OrderEvent:
    """What one call did to an order: `kind` is `fill`, `qty_cancelled`, `blocked` or a status
    name; `status` is the order's status after it. A fill the session loop made carries its
    price (raw, unless a preset's slippage moved it) and its cash entry in minor units; a
    quantity cancelled for lack of cash, the price it was not bought at. A ruined sleeve's
    decision, which is skipped, and an order intent the small-order filter or the band does
    not make, record `order_suppressed` (5.6.2, 5.6.7): `NO_ORDER`, no quantity, and
    `CANCELLED` in `status`, since nothing was ordered. `quantities`: the
    order's requested, filled, cancelled and remaining quantities after the event, which
    `orders.parquet` carries (5.9.1); `None` for the decision's event, which belongs to no
    order (#921 Decisions, 7). `counted`: the report's count of 5.6.5 the event adds one to,
    `limit_close_blocks` or `liquidation_trading_fills`; no file carries it yet. A fill's
    `costs`: (component, minor units) of 5.6.8, each a deduction apart from `cash_minor`, and
    `cost_unrounded` their sum before rounding, in minor units (INV-06); `()`: none booked."""

    order_seq: int
    kind: str
    reason: str | None
    qty: int
    status: Status
    price: float = float("nan")
    cash_minor: int = 0
    quantities: tuple[int, int, int, int] | None = None
    counted: str | None = None
    costs: tuple[tuple[str, int], ...] = ()
    cost_unrounded: float = 0.0
    capacity_bound_reason: str | None = None  # a fill's, where the volume cap held it (5.6.6)
    #: 5.6.6's count: an open-phase fill of a package that gives `open_auction_volume` whose
    #: cell is null, so the session's volume term stood in for the auction's (#1154).
    open_auction_null: bool = False
    #: 5.6.5: an order event's, true in its name's listing session and false in any other;
    #: the decision's event of no order leaves it `None` (#1087 Decisions, 4 and 5). The loop
    #: sets it as a session ends (`_loop.finish`).
    new_listing: bool | None = None
    #: A decision's event of no order where the intent was of one name, `small` or `band`
    #: (5.6.7): that name's position; `None` on an order's event, which its row names.
    instrument_idx: int | None = None


def quantities(state: AccountState, row: int) -> tuple[int, int, int, int]:
    """Order `row`'s requested, filled, cancelled and remaining quantities."""
    return (int(state.order_requested_qty[row]), int(state.order_filled_qty[row]),
            int(state.order_cancelled_qty[row]), int(state.order_remaining_qty[row]))  # fmt: skip


def add(state: AccountState, **cells: Any) -> AccountState:
    """The table with one more order, `NEW`: `cells` are its columns without the `order_`
    prefix; `requested_qty` is the whole of `remaining_qty`, and the row is its `order_seq`."""
    if not _NEEDED <= set(cells) <= _NEEDED | _CHOSEN or cells["requested_qty"] < 0:
        raise AssertionError(f"an order is not added with {sorted(cells)}, or for less than 0")
    n = len(state.order_seq)
    row = {"seq": n, "purpose": Purpose.REBALANCE, "type": OrderType.MARKET, "at": At.OPEN,
           "tif": Tif.GTC, "limit_price": np.nan, "stop_price": np.nan, "max_age_sessions": -1,
           "filled_qty": 0, "cancelled_qty": 0, "remaining_qty": cells["requested_qty"],
           "trigger_state": TriggerState.UNTRIGGERED, "status": Status.NEW, "oco_group": -1,
           "age_sessions": 0, "decision_id_idx": -1} | cells  # fmt: skip
    columns = {f"order_{k}": getattr(state, f"order_{k}") for k in row}
    grown: dict[str, Any]
    grown = {k: np.append(c, np.asarray(row[k[6:]], c.dtype)) for k, c in columns.items()}
    return dataclasses.replace(state, **grown)


def end_status(requested_qty: int, filled_qty: int) -> Status:
    """The end status of an order with nothing remaining: `FILLED` only when something was
    asked and all of it filled; an order rebased to 0 is `CANCELLED` (#911 Decisions)."""
    return Status.FILLED if filled_qty == requested_qty > 0 else Status.CANCELLED


def _apply(state: AccountState, row: int, kind: str, reason: str | None, to: Status | None,
           *, filled: int = 0, cancelled: int = 0) -> tuple[AccountState, OrderEvent]:  # fmt: skip
    """Move `filled` and `cancelled` out of the remaining quantity, then go to `to`, or to the
    end status when nothing remains; INV-18 is checked before and after."""
    seq, was = int(state.order_seq[row]), Status(int(state.order_status[row]))
    quantities = [int(getattr(state, f"order_{k}_qty")[row])
                  for k in ("requested", "filled", "cancelled", "remaining")]  # fmt: skip
    requested, done, gone, left = quantities
    moved = filled + cancelled
    if not TRANSITIONS[was]:
        raise AssertionError(f"order {seq}: {was.name} is an end status")
    if min(quantities) < 0 or requested != done + gone + left or not 0 <= moved <= left:
        raise AssertionError(f"order {seq}: INV-18 broken: {quantities}, moving {moved}")
    if reason is not None and reason not in REASONS:
        raise AssertionError(f"order {seq}: {reason!r} is not a reason of 5.6.2")
    done, gone, left = done + filled, gone + cancelled, left - moved
    stays = to is None and left > 0  # a quantity event that leaves the order alive
    if to is None:
        to = was if stays else end_status(requested, done)
    if not stays and to not in TRANSITIONS[was]:
        raise AssertionError(f"order {seq}: {was.name} -> {to.name} is not a transition of 5.6.2")
    after = {"filled_qty": done, "cancelled_qty": gone, "remaining_qty": left, "status": to}
    columns: dict[str, Any] = {f"order_{k}": getattr(state, f"order_{k}").copy() for k in after}
    for name, value in after.items():
        columns[f"order_{name}"][row] = value
    event = OrderEvent(seq, kind, reason, moved, to, quantities=(requested, done, gone, left))
    return dataclasses.replace(state, **columns), event


def move(state: AccountState, row: int, to: Status) -> tuple[AccountState, OrderEvent]:
    """A status transition that moves no quantity: to `ACCEPTED`, or to `TRIGGERED`, which
    also sets the trigger state for good. The other statuses say something about the
    quantities, so each is entered by the function that moves them."""
    if to not in (Status.ACCEPTED, Status.TRIGGERED):
        seq = int(state.order_seq[row])
        raise AssertionError(f"order {seq}: {to.name} is not entered without its quantities")
    state, event = _apply(state, row, to.name, None, to)
    if to is Status.TRIGGERED:
        triggered = state.order_trigger_state.copy()
        triggered[row] = TriggerState.TRIGGERED
        state = dataclasses.replace(state, order_trigger_state=triggered)
    return state, event


def qty_cancelled(
    state: AccountState, row: int, qty: int, reason: str
) -> tuple[AccountState, OrderEvent]:
    """The quantity event: `qty` leaves the remaining quantity for `cancelled_qty`. It is not a
    status transition; only when nothing remains does the order end, `CANCELLED` by `reason`."""
    return _apply(state, row, "qty_cancelled", reason, None, cancelled=qty)


def end(state: AccountState, row: int, to: Status, reason: str) -> tuple[AccountState, OrderEvent]:
    """The whole order to `CANCELLED`, `EXPIRED` or `REJECTED`: what remains moves to
    `cancelled_qty`, what filled stays (#911 Decisions: 500 / 0 / 500 / 0, and 500 / 200 /
    300 / 0 with 200 filled). An exit order does not expire (5.6.2)."""
    exit_expiring = to is Status.EXPIRED and state.order_purpose[row] == Purpose.EXIT
    if to not in (Status.CANCELLED, Status.EXPIRED, Status.REJECTED) or exit_expiring:
        raise AssertionError(f"order {int(state.order_seq[row])}: {to.name} is not ended this way")
    left = int(state.order_remaining_qty[row])
    return _apply(state, row, to.name, reason, to, cancelled=left)


def cancel(state: AccountState, row: int, reason: str) -> tuple[AccountState, OrderEvent]:
    """The whole order to `CANCELLED` (`end`)."""
    return end(state, row, Status.CANCELLED, reason)


def fill(state: AccountState, row: int, qty: int) -> tuple[AccountState, OrderEvent]:
    """`qty` shares fill: the order's quantities, its status (`PARTIALLY_FILLED` while some
    remains) and the holding, whose sign an order does not cross and of which a sell takes
    no more than is sellable; that the caller's quantity respects both is `blocked` and
    `over_cover`'s work. Shares bought are sellable at once (the immediate-settlement model).
    The price, the cash and `avg_cost` are the fill's."""
    seq, side = int(state.order_seq[row]), Side(int(state.order_side[row]))
    left = int(state.order_remaining_qty[row]) - qty
    to = Status.PARTIALLY_FILLED if left > 0 else None
    if qty <= 0:
        raise AssertionError(f"order {seq}: a fill of {qty}")
    state, event = _apply(state, row, "fill", None, to, filled=qty)
    i = int(state.order_instrument_idx[row])
    held = int(state.qty[i])
    signed = qty if side in (Side.BUY, Side.BUY_TO_COVER) else -qty
    kept = {Side.BUY: held >= 0, Side.SELL: held + signed >= 0, Side.SELL_SHORT: held <= 0,
            Side.BUY_TO_COVER: held + signed <= 0}  # fmt: skip
    holding, sellable = state.qty.copy(), state.sellable_qty.copy()
    if not kept[side] or (side is Side.SELL and qty > sellable[i]):
        raise AssertionError(
            f"order {seq}: {side.name} {qty} crosses the holding {held} (sellable {sellable[i]})"
        )
    holding[i] += signed
    if side in (Side.BUY, Side.SELL):  # the sellable quantity is a long holding's
        sellable[i] += signed
    return dataclasses.replace(state, qty=holding, sellable_qty=sellable), event


def rebase(state: AccountState, row: int, ratio: Fraction,
           lot: int) -> tuple[AccountState, list[OrderEvent]]:  # fmt: skip
    """5.6.10's `order_rebased`: a live order's quantities by `ratio`, each by integer division,
    `remaining'` rounded down to whole lots and `cancelled'` what is left (INV-18). The status
    does not change (#914 Decisions, 5). The event's `qty` is what the rebase put into
    `cancelled_qty` beyond the old one converted, and it carries `split_fraction` only when
    that is more than 0 (Decisions, 6). An order left with nothing remaining ends, a second
    event: `FILLED` when all it asks filled, else `CANCELLED(split_fraction)` (Decisions,
    18). The ratio is the caller's to record."""
    seq, was = int(state.order_seq[row]), Status(int(state.order_status[row]))
    names = ("requested", "filled", "cancelled", "remaining")
    requested, done, gone, left = (int(getattr(state, f"order_{k}_qty")[row]) for k in names)
    if not TRANSITIONS[was] or lot <= 0 or requested != done + gone + left:
        raise AssertionError(f"order {seq}: {was.name}, lot {lot}, is not rebased")
    if state.order_type[row] != OrderType.MARKET or state.order_purpose[row] != Purpose.REBALANCE:
        raise NotImplementedError(
            "a limit or stop price, or an exit order, across a share event: T3.6"
        )
    num, den = ratio.numerator, ratio.denominator
    after = [requested * num // den, done * num // den, 0, (left * num // den) // lot * lot]
    after[2] = after[0] - after[1] - after[3]  # never below 0: floor(a) + floor(b) <= floor(a + b)
    columns: dict[str, Any] = {f"order_{k}_qty": getattr(state, f"order_{k}_qty").copy()
                               for k in names}  # fmt: skip
    for name, value in zip(names, after, strict=True):
        columns[f"order_{name}_qty"][row] = value
    state = dataclasses.replace(state, **columns)
    moved = after[2] - gone * num // den
    why = "split_fraction" if moved > 0 else None
    events = [OrderEvent(seq, "order_rebased", why, moved, was, quantities=quantities(state, row))]
    if after[3] == 0:  # nothing left to fill: 5.6.2's end status (#914 Decisions, 18)
        to = end_status(after[0], after[1])
        why = "split_fraction" if to is Status.CANCELLED else None
        state, event = _apply(state, row, to.name, why, to)
        events.append(event)
    return state, events
