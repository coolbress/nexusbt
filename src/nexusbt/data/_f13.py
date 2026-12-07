"""Spec 4.5 F-13: an instrument that left the market with no `delistings` row gets one built in
memory, the row TDS 5.13 describes for an exit whose consideration is not known, read as a
package's such row is (5.6.13): `unobserved`, its returns, range and `policy_id` null.
"""

from __future__ import annotations

import bisect
import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from nexusbt.contracts import ID_COLUMN as ID

#: The id of a row F-13 builds, and the mark it carries for 5.6.13's stop to say so.
ID_FORM = "F-13:{}"
MARK = "fallback"


def exit_day(row: Mapping[str, Any], sessions: Sequence[dt.date],
             watermark: dt.date | None) -> dt.date | None:  # fmt: skip
    """The `exit_date` of instrument row `row`: its `delisted_on`; without one, the session
    after a `last_session` before the watermark, or that session itself where `sessions`
    holds no later one (TDS 5.13, #747); None where the instrument did not leave."""
    delisted: dt.date | None = row.get("delisted_on")
    if delisted is not None:
        return delisted
    last = row.get("last_session")
    if last is None or watermark is None or not last < watermark:
        return None
    after = bisect.bisect_right(sessions, last)
    return sessions[after] if after < len(sessions) else last


def missing(instruments: Iterable[Mapping[str, Any]], exits: Iterable[Mapping[str, Any]],
            sessions: Sequence[dt.date],
            watermark: dt.date | None) -> dict[str, dt.date]:  # fmt: skip
    """The instruments of `instruments` that left with no row in `exits`, each with its
    `exit_date`."""
    have = {r[ID] for r in exits}
    found = {}
    for row in instruments:
        day = exit_day(row, sessions, watermark)
        if day is not None and row[ID] not in have:
            found[str(row[ID])] = day
    return found


def built(instrument_id: str, exit_date: dt.date, ref_price: float,
          ref_date: dt.date | None) -> dict[str, Any]:  # fmt: skip
    """F-13's row: `ref_price` the last valid raw close, `ref_date` its bar's date (NaN and
    None where the instrument has no valid close), its last trading date that date too."""
    return {
        "delisting_id": ID_FORM.format(instrument_id), ID: instrument_id,
        "exit_date": exit_date, "last_trading_date": ref_date, "ref_date": ref_date,
        "ref_price": ref_price, "exit_value_status": "unobserved", "ret_observed": None,
        "ret_observed_includes_distributions": None, "ret_policy": None, "ret_lo": None,
        "ret_hi": None, "policy_id": None, "pay_date": None, "handled_by_event_id": None,
        "ts_value_available": None, "ts_exit_known": None, MARK: "F-13",
    }  # fmt: skip
