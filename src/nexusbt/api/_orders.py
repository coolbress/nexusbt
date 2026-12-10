"""The details' `orders` line (spec 3.9; T3.13d, #920 Decision 5): how the run's orders ended,
counted from the orders' events, the one source the order table (T3.14a) will write.

Each order is counted once, by how it ended: `filled` is the end status `FILLED`; `partial` is
some quantity filled and an end status that is not `FILLED`; `expired` and `cancelled` are
nothing filled and that end status. An order still open at the run's end with some quantity
filled is `partial` (its end status is not `FILLED`); one open with nothing filled is none of
the four (`open`), and one `REJECTED` is `rejected` (the line has no place for it, the
manifest does).
`insufficient_cash` marks the orders that had quantity cut for lack of cash, whatever their end
status, with the money not spent (the cut quantity at the price the allocation used, costs not
included). `not filled` counts, per reason name of 5.6.2, the (order, session) pairs where the
order did not fill (`u`) and those where it filled in part (`p`)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from nexusbt.api._text import count, money
from nexusbt.contracts import Phase
from nexusbt.execution import SimResult
from nexusbt.execution._orders import NO_ORDER

_SHOWN = 5  # the five largest names (3.9)


def _reason(events: list[Any]) -> str:
    """The one reason of an order's session (5.6.2): the last event with a reason, the loop
    having left out a `blocked` where quantity left the order; an expiry does not hide the
    cause, so a `blocked` of the session is read instead of the `EXPIRED` after it."""
    last = events[-1]
    blocked = [e for e in events if e.kind == "blocked"]
    return str((blocked[-1] if blocked and last.kind == "EXPIRED" else last).reason)


def counts(result: SimResult, *, auction: bool = False) -> dict[str, Any]:
    """The manifest's `data.orders`: the counts the `orders` line reads. `auction`: the run
    read the bars' `open_auction_volume` under `volume_cap = "session"`, so the counts hold
    the open-phase fills, those the opening auction's term bound (#1154 Decisions 2, 3) and
    those whose auction cell was null, so the session's term stood in (5.6.6's count);
    without it they are not there, and the record is as before."""
    status: dict[int, str] = {}
    filled: defaultdict[int, int] = defaultdict(int)
    cut: set[int] = set()
    amount = 0.0
    fills = bound = opened = by_auction = null = 0
    pairs: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    suppressed = {"small": 0, "band": 0}
    for step in result.steps:
        why: dict[int, list[Any]] = {}
        session = {event.order_seq for _, event in step.events if event.kind == "fill"}
        for phase, event in step.events:
            if event.order_seq == NO_ORDER:  # a decision's, of no order (#921 Decisions, 7)
                if event.reason in suppressed:  # an intent 5.6.7's filter did not make
                    suppressed[event.reason] += 1
                continue
            status[event.order_seq] = event.status.name
            if event.kind == "fill":
                filled[event.order_seq] += event.qty
                fills += 1
                bound += event.capacity_bound_reason == "bar_volume"  # ψ's term (5.6.6)
                opened += phase is Phase.OPEN
                by_auction += event.capacity_bound_reason == "open_auction_volume"
                null += event.open_auction_null
            if event.kind == "qty_cancelled" and event.reason == "insufficient_cash":
                cut.add(event.order_seq)
                amount += event.qty * event.price
            if event.reason is not None:
                why.setdefault(event.order_seq, []).append(event)
        for seq, events in why.items():
            pairs[_reason(events)][seq in session] += 1
    end = list(status.items())
    done = {"filled": 0, "partial": 0, "expired": 0, "cancelled": 0, "rejected": 0, "open": 0}
    for seq, name in end:
        if name == "FILLED":
            done["filled"] += 1
        elif name in ("EXPIRED", "CANCELLED", "REJECTED"):
            key = "partial" if filled[seq] and name != "REJECTED" else name.lower()
            done[key] += 1
        else:
            done["partial" if filled[seq] else "open"] += 1
    found = done | {
        "insufficient_cash": {"orders": len(cut), "amount": amount},
        "not_filled": {name: list(pair) for name, pair in sorted(pairs.items())},
        "fills": fills, "psi_bound_fills": bound, "suppressed": suppressed,
    }  # fmt: skip
    if auction:
        found |= {"open_fills": opened, "auction_bound_open_fills": by_auction,
                  "open_auction_null_fills": null}  # fmt: skip
    return found


def line(found: Mapping[str, Any], currency: str) -> str:
    """3.9's `orders` line from `data.orders`. `ψ-bound fills` are the fills whose
    `capacity_bound_reason` is `bar_volume`, of all fills (5.6.6); `suppressed` counts the
    order intents the small-order filter and the band did not make (5.6.7), 0 with both off.
    `; auction-bound open fills {o}/{n}`, where the counts hold them: the fills whose reason is
    `open_auction_volume`, of the open-phase fills (#1154 Decisions 3)."""
    cash = found["insufficient_cash"]
    auction = (f"; auction-bound open fills {count(found['auction_bound_open_fills'])}/"
               f"{count(found['open_fills'])}") if "open_fills" in found else ""  # fmt: skip
    pairs = sorted(found["not_filled"].items(), key=lambda kv: (-sum(kv[1]), kv[0]))[:_SHOWN]
    why = ", ".join(f"{name} {count(u)}/{count(p)}" for name, (u, p) in pairs) or "none"
    suppressed = found["suppressed"]
    return (
        f"filled {count(found['filled'])} · partial {count(found['partial'])}"
        f" · expired {count(found['expired'])} · cancelled {count(found['cancelled'])}"
        f" (insufficient_cash {count(cash['orders'])}, {money(cash['amount'], currency)} "
        f"{currency}) · not filled: {why} · ψ-bound fills {count(found['psi_bound_fills'])}/"
        f"{count(found['fills'])}{auction} · suppressed: small {count(suppressed['small'])}, "
        f"band {count(suppressed['band'])}"
    )
