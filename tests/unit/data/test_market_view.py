"""`data.market_view` (#918): one market of a synthetic package (spec 4.8) as the session
loop's runner reads it; each value is checked against the package's own rows."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.contracts import AccountingDataError
from nexusbt.data import CapabilityRequest, DataConfig, _view, market_view, open_snapshot
from nexusbt.testing.synth import make_snapshot, read

pytestmark = pytest.mark.unit
BACKTEST = CapabilityRequest(frozenset({"backtest"}))
HALT = {"dataset": "tradability_daily", "instrument_id": "KR:T00002",
        "session_date": dt.date(2020, 1, 8), "halted_full_day": True}  # fmt: skip
EXIT = {"dataset": "delistings", "instrument_id": "KR:T00003",
        "exit_date": dt.date(2020, 2, 3), "exit_value_status": "observed"}  # fmt: skip
SPLIT = {"dataset": "corporate_actions", "instrument_id": "KR:T00001", "kind": "split",
         "ex_date": dt.date(2020, 1, 20), "ratio_num": 2, "ratio_den": 1}  # fmt: skip


def test_market_view_reads_the_package(tmp_path: Path) -> None:
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 2, 28),
                         events=[HALT, EXIT, SPLIT])  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root), required=BACKTEST)
    # 2020-01-06 to 2020-01-31: the third session to the 20th of the calendar's 40 (no
    # session on 24 and 27 January, Seollal).
    view = market_view(snapshot, "KR", dt.date(2020, 1, 6), dt.date(2020, 1, 31))
    assert (view.market, view.snapshot_id, view.currency, view.minor_unit) == (
        "KR", "synth-0001", "KRW", 0)  # fmt: skip
    assert (len(view.calendar), view.first, view.open_price.shape) == (40, 2, (18, 3))
    assert view.calendar[19] == dt.date(2020, 1, 31)
    assert view.calendar[view.first] == dt.date(2020, 1, 6)
    assert view.ts_open[view.first] == dt.datetime(2020, 1, 6, tzinfo=dt.UTC)  # 09:00 Seoul
    assert view.instruments == ("KR:T00001", "KR:T00002", "KR:T00003")
    assert view.lot.tolist() == [1, 1, 1]
    # The raw bars, row for row, as the package holds them.
    bars = read(root, "bars_1d").to_pylist()
    on = {(r["instrument_id"], r["session_date"]): r for r in bars}
    for k, day in enumerate(view.calendar[2:20]):
        for j, name in enumerate(view.instruments):
            row = on.get((name, day))
            assert row is not None
            close = np.nan if row["close"] is None else row["close"]  # null: the halt's
            assert view.close_price[k, j] == pytest.approx(close, nan_ok=True)
            assert view.open_price[k, j] == pytest.approx(row["open"] or np.nan, nan_ok=True)
    # Before the view: each name's last valid close (above 0) of 2 or 3 January, and its
    # session.
    assert view.close_before is not None
    assert view.close_before_session is not None
    for j, name in enumerate(view.instruments):
        rows = [(t, on[(name, view.calendar[t])]["close"]) for t in (0, 1)]
        valid = [(t, c) for t, c in rows if c is not None and c > 0]
        t, close = valid[-1] if valid else (-1, np.nan)
        assert (int(view.close_before_session[j]), view.close_before[j]) == pytest.approx(
            (t, close), nan_ok=True)  # fmt: skip
    # The package's full-day halts on the view's cells, the injected one of KR:T00002 on
    # 2020-01-08 (the view's row 2) among them.
    assert view.halted_full_day is not None
    halts = {(r["instrument_id"], r["session_date"]) for r in
             read(root, "tradability_daily").to_pylist() if r["halted_full_day"]}  # fmt: skip
    seen = {(view.instruments[j], view.calendar[2 + k])
            for k, j in np.argwhere(view.halted_full_day).tolist()}  # fmt: skip
    assert seen == {(i, d) for i, d in halts if dt.date(2020, 1, 6) <= d <= dt.date(2020, 1, 31)}
    assert view.halted_full_day[2, 1]
    assert view.obs_status[2, 1] == 2  # halted
    # The delisting row as the package gives it, and the resolver over the whole package
    # and before the split was known.
    assert [(r["instrument_id"], r["exit_date"]) for r in view.delistings] == [
        ("KR:T00003", dt.date(2020, 2, 3))]  # fmt: skip
    chains = view.actions(None).chains.values()
    rows = read(root, "corporate_actions").to_pylist()
    assert {r.event_id for r in chains} <= {r["event_id"] for r in rows}
    assert {r.instrument_id for r in chains} == {r["instrument_id"] for r in rows}
    assert ("split", "KR:T00001") in {(r.kind, r.instrument_id) for r in chains}
    early = view.actions(dt.datetime(2019, 1, 1, tzinfo=dt.UTC)).chains
    assert all(r.event_id is None for r in early.values())
    # Each name's listing session from its `instruments` row (5.6.5): `listed_on`'s position
    # where `listed_on_censored` is false, -1 where it is not.
    listed = {r["instrument_id"]: r for r in read(root, "instruments").to_pylist()}
    assert view.listing_session is not None
    assert view.listing_session.tolist() == [
        view.calendar.index(listed[n]["listed_on"])
        if listed[n]["listed_on_censored"] is False else -1 for n in view.instruments]  # fmt: skip


def test_listing_session_only_where_the_listing_is_not_censored() -> None:
    # TDS 5.1 (Decided by the owner, 2026-12-10.): only `false` says `listed_on` is the
    # listing day; `true`, null, a day off the calendar and a name without a row give -1.
    days = np.array(["2024-05-02", "2024-05-03", "2024-05-07"], dtype="datetime64[D]")
    may = [dt.date(2024, 5, d) for d in (3, 3, 3, 6)]
    rows = pa.table({"instrument_id": ["A", "B", "C", "D"], "listed_on": may,
                     "listed_on_censored": [False, None, True, False]})  # fmt: skip
    ids = ("A", "B", "C", "D", "E")
    found = _view._listing_sessions(rows, ids, days)
    assert found is not None
    assert found.tolist() == [1, -1, -1, -1, -1]
    absent = _view._listing_sessions(rows.drop_columns(["listed_on_censored"]), ids, days)
    assert absent is not None
    assert absent.tolist() == [-1] * 5
    assert _view._listing_sessions(None, ids, days) is None


def test_lot_from_the_pack_where_the_instrument_has_none() -> None:
    def lots(sizes: Sequence[float | None], pack: int | None) -> tuple[list[int], tuple[str, ...]]:
        table = pa.table({"instrument_id": ["A", "B"][: len(sizes)], "lot_size": sizes})
        found, said = _view._lots(table, ("A", "B"), "KR", pack, ("snap", "synth"))
        return found.tolist(), said

    assert lots([10.0, 5.0], 1) == ([10, 5], ())
    # a null lot, or no row at all, takes the pack's, and the run says for how many
    for sizes in ([10.0, None], [10.0]):
        assert lots(sizes, 1) == ([10, 1], ("lot 1 from the KR pack (1 instruments)",))
    assert lots([None, None], 100)[1] == ("lot 100 from the KR pack (2 instruments)",)
    bare = pa.table({"instrument_id": ["A", "B"]})  # no `lot_size` column: every lot is null
    found, said = _view._lots(bare, ("A", "B"), "KR", 1, ("snap", "synth"))
    assert (found.tolist(), said) == ([1, 1], ("lot 1 from the KR pack (2 instruments)",))
    with pytest.raises(AccountingDataError, match="lot_size unknown for 1 instruments in KR: B"):
        lots([10.0, None], None)
    for wrong in (0.0, 2.5, -10.0, np.nan, np.inf):  # E13 even with a pack lot to take
        with pytest.raises(AccountingDataError, match="not a positive whole number for 1"):
            lots([10.0, wrong], 1)


def test_market_view_stops_where_it_would_choose(tmp_path: Path) -> None:
    # A market under the generic pack (`allow_untested`): its minor unit has no source yet.
    root = make_snapshot(tmp_path, preset="tiny", markets=("ZZ",))
    snapshot = open_snapshot(DataConfig(path=root, allow_untested=True), required=BACKTEST)
    day = snapshot.calendar("ZZ").dates[0].item()
    with pytest.raises(NotImplementedError, match="generic pack: its minor unit"):
        market_view(snapshot, "ZZ", day, day)
