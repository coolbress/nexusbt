"""4.4 step 4's exact ratios, checked at every open (TDS 5.11 A010; spec 5.6.1, R3-06, #188)."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import pyarrow.parquet as pq

from nexusbt.contracts import ID_COLUMN as ID
from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy
from nexusbt.data._datasets import chosen
from nexusbt_tds.actions import CASH_DISTRIBUTIONS, SPLIT_LIKE
from nexusbt_tds.adjustments import SHARE_KINDS
from nexusbt_tds.keys import listed
from nexusbt_tds.manifest import Manifest

#: The `corporate_actions` columns read (TDS 5.11).
COLUMNS = ("event_id", ID, "kind", "ratio_num", "ratio_den", "ratio_new_per_old",
           "share_factor", "ts_announced", "ts_terms_available", "ts_effective", "revision_of",
           "status", "cash_per_share")  # fmt: skip
#: 5.6.1's share-changing events, the ones an instrument is excluded for.
EXCLUDING = frozenset({"split", "reverse_split", "bonus_issue", "stock_dividend",
                       "capital_reduction", "rights_issue", "spinoff", "stock_merger",
                       "mixed_merger"})  # fmt: skip
REL_TOL = 1e-12  # A010's own threshold (TDS 5.11), applied at open (4.4-4)


@dataclass(frozen=True, slots=True)
class RatioExclusion:
    """An (instrument, event) 5.6.1 excludes the instrument for, from `visible` = v(e) on
    (`ts_announced`, else `ts_terms_available`, else `ts_effective`) to the end of the run;
    `cause` is `ca_ratio_missing` or `ca_ratio_disagrees` (#188)."""

    instrument_id: str
    event_id: str
    cause: str
    visible: dt.datetime


def check_ratios(
    manifest: Manifest, markets: Collection[str], policy: DecimalRatioPolicy
) -> tuple[tuple[RatioExclusion, ...], int]:
    """4.4-4 on the rows of `markets` (all when none is named): E13 for only one of ratio_num
    and ratio_den, or either <= 0, and for a published cash amount that is null; then each
    live share event without an exact ratio, or with
    one off its f64 column, follows `policy`. Returns the exclusions and the events read
    literally."""
    rows = list(_rows(manifest, "corporate_actions", COLUMNS))
    if markets:
        market = {r[ID]: r["market"] for r in _rows(manifest, "instruments", (ID, "market"))}
        rows = [r for r in rows if market.get(r[ID]) in markets]
    invalid = [r["event_id"] for r in rows if _malformed(r["ratio_num"], r["ratio_den"])]
    if invalid:
        raise _e13(manifest, invalid, "only one of ratio_num/ratio_den, or either <= 0")
    revised = {r["revision_of"] for r in rows}  # an older version gives way to the latest
    live = [r for r in rows if r["event_id"] not in revised and r["status"] != "cancelled"]
    _check_amounts(manifest, live)
    doubtful = [(r, cause) for r in live if (cause := _doubt(r))]
    if doubtful and policy is DecimalRatioPolicy.REQUIRE_EXACT:
        ids = [r["event_id"] for r, _ in doubtful]
        raise _e13(manifest, ids, "no exact ratio, or one off its f64 column")
    if policy is DecimalRatioPolicy.LITERAL:  # nothing to read is refused, not guessed (#446)
        if unread := [r["event_id"] for r, _ in doubtful if _f64(r) is None]:
            raise _e13(manifest, unread, "no exact ratio and no f64 ratio to read literally",
                       fix="use the default [corporate_actions] decimal_ratio ="
                       " 'exclude_instrument', or a package with ratio_num/ratio_den")  # fmt: skip
        return (), len(doubtful)
    return tuple(RatioExclusion(r[ID], r["event_id"], cause, _visible(r))
                 for r, cause in doubtful), 0  # fmt: skip


def _malformed(num: int | None, den: int | None) -> bool:
    if num is None or den is None:
        return (num is None) != (den is None)
    return num <= 0 or den <= 0


def _doubt(r: dict[str, Any]) -> str | None:
    """5.6.1's cause for a share event's ratio, None when it is exact and agrees. A capital
    reduction or rights issue needs one only with a `ratio_new_per_old`, as A010 reads TDS
    5.11 (a share consolidation, an allotment ratio; #446)."""
    kind, num, den = r["kind"], r["ratio_num"], r["ratio_den"]
    if kind not in EXCLUDING:
        return None
    if num is None:  # both missing: `_malformed` took one-sided rows
        needed = kind in SHARE_KINDS or r["ratio_new_per_old"] is not None
        return "ca_ratio_missing" if needed else None
    if (f64 := _f64(r)) is not None and not math.isclose(num / den, f64, rel_tol=REL_TOL):
        return "ca_ratio_disagrees"
    return None


def _f64(r: dict[str, Any]) -> float | None:
    """The f64 column the exact ratio is the quotient of: `share_factor` for split-like kinds,
    else `ratio_new_per_old` (plus the old share for a bonus issue or stock dividend)."""
    if r["kind"] in SPLIT_LIKE and r["share_factor"] is not None:
        return float(r["share_factor"])
    ratio = r["ratio_new_per_old"]
    if ratio is None:
        return None
    return float(1 + ratio if r["kind"] in ("stock_dividend", "bonus_issue") else ratio)


def _visible(r: dict[str, Any]) -> dt.datetime:
    shown: dt.datetime = r["ts_announced"] or r["ts_terms_available"] or r["ts_effective"]
    return shown.astimezone(dt.UTC)  # TDS time columns are UTC (`ts_us`)


def _rows(manifest: Manifest, kind: str, columns: Sequence[str]) -> Iterator[dict[str, Any]]:
    """`columns` of each row of the one dataset of `kind` the engine reads, None where a file
    lacks the column; none with no such dataset or two or more (4.3, #551)."""
    if (ds := chosen(manifest.data).get(kind)) is not None:
        for rel, parts in listed(manifest.root, ds):
            path = manifest.root / rel
            present = [c for c in columns if c in pq.read_schema(path).names]
            for row in pq.read_table(path, columns=present).to_pylist():
                yield dict.fromkeys(columns) | parts | row


FIX = ("correct the rows in the producer's package and build it again; a missing or disagreeing"
       " ratio follows [corporate_actions] decimal_ratio (5.6.1)")  # fmt: skip


def _check_amounts(manifest: Manifest, live: Sequence[dict[str, Any]]) -> None:
    """4.4-4's amount of a cash distribution (#874): E13, naming the events, for a null
    `cash_per_share` where `ts_terms_available` says it was published; never read as 0."""
    events = [r["event_id"] for r in live if r["kind"] in CASH_DISTRIBUTIONS
              and r["cash_per_share"] is None and r["ts_terms_available"] is not None]  # fmt: skip
    if not events:
        return
    snapshot, name = _source(manifest)
    raise AccountingDataError(
        what=f"dividend {_shown(events)} has ts_terms_available but no cash_per_share",
        where=f"snapshot {snapshot} corporate_actions",
        why="ts_terms_available says the amount was published, and it is never read as zero",
        fix="ask the producer for the amount",
        more="spec 4.4 step 4 and 6.6 E13; tds check <package> --level full does not report"
        " this rule, the engine's own",
        layer=f"data — snapshot {snapshot} / corporate_actions / column cash_per_share"
        f" / producer {name}",
    )


def _shown(events: Sequence[str]) -> str:
    return ", ".join(events[:10]) + (f" and {len(events) - 10} more" if len(events) > 10 else "")


def _source(manifest: Manifest) -> tuple[str, str]:
    """The snapshot's id and its producer's name, for an error's layer line."""
    producer = manifest.data.get("producer")
    name = producer.get("name", "-") if isinstance(producer, dict) else "-"
    return str(manifest.data.get("snapshot_id", manifest.root.name)), str(name)


def _e13(
    manifest: Manifest, events: Sequence[str], what: str, fix: str = FIX
) -> AccountingDataError:
    shown = _shown(events)
    snapshot, name = _source(manifest)
    return AccountingDataError(
        what=f"{len(events)} corporate action(s) with {what}: {shown}",
        where=f"snapshot {snapshot} corporate_actions",
        why="share quantities are computed from the exact ratio only (5.6.1, TDS 5.11 A010)",
        fix=fix,
        more="spec 4.4 step 4 and 5.6.1; tds check <package> --level full",
        layer=f"data — snapshot {snapshot} / corporate_actions / column ratio_num, ratio_den"
        f" / producer {name}",
    )
