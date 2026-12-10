"""5.6.6's opening-auction term (#1154): an open-phase fill's second term is
`psi_open x open_auction_volume` where the bars hold the column; the label and the orders line
say so."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nexusbt as nx
from nexusbt.accounting import AccountState
from nexusbt.api import _orders, _record
from nexusbt.api._headline import FILL_CAP, FILL_CAP_AUCTION, fill_cap_said
from nexusbt.api._run import run_backtest
from nexusbt.contracts import SessionInputs
from nexusbt.data import CapabilityRequest, DataConfig, _view, market_view, open_snapshot
from nexusbt.execution import SimConfig, SimResult, _step, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._feed import Feed
from nexusbt.execution._orders import Side
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.hash import write_hashes

if TYPE_CHECKING:
    from nexusbt.data import Snapshot

pytestmark = pytest.mark.unit
ONE = np.ones(1, np.int64)
NAN = math.nan


def _cap(auction: float, volume: float = 10_000.0,
         prior: bool = False) -> tuple[list[int], list[int]]:  # fmt: skip
    """A buy of 1,000 on one instrument: ADV 10,000 over 20 sessions, eta 0.05 (500), psi and
    psi_open 0.10."""
    took, why = _step.volume_cap(
        np.array([1_000], np.int64), np.array([Side.BUY], np.int8), np.zeros(1, np.int32),
        np.zeros(1, np.int64), np.array([10_000.0]), np.array([20], np.int64),
        np.array([volume]), ONE, 0.05, 0.10, 10, np.array([auction]), 0.10,
        _step.PRIOR_CAP if prior else _step.SESSION_CAP,
    )  # fmt: skip
    return took.tolist(), why.tolist()


def test_the_auction_term_replaces_the_session_term() -> None:
    # 0.10 x 3,000 = 300 < 500: the auction's term binds, reason 4 `open_auction_volume`.
    assert _cap(3_000.0) == ([300], [4])
    assert _step.CAP_REASONS[4] == "open_auction_volume"
    # A large auction leaves the ADV term the smaller: 500, `adv`.
    assert _cap(90_000.0) == ([500], [1])
    # A null cell keeps 0.10 x the session's volume: 0.10 x 3,000 = 300, `bar_volume`.
    assert _cap(NAN, volume=3_000.0) == ([300], [2])
    # The auction's term reads no session volume: a null `volume` is no block where it is given
    # (decided 2026-12-10, #1154); with neither, `capacity_unknown` as before.
    assert _cap(3_000.0, volume=NAN) == ([300], [4])
    assert _cap(NAN, volume=NAN) == ([0], [3])
    # `"prior"` keeps the ADV term alone.
    assert _cap(3_000.0, prior=True) == ([500], [1])


def _order(at: o.At) -> AccountState:
    return o.add(AccountState.start(1, 100_000_000), instrument_idx=0, side=Side.BUY,
                 requested_qty=1_000, decision_price=10_000.0, at=at,
                 eligible_from_session=1)  # fmt: skip


def _session(auction: list[float] | None, volume: float = 10_000.0) -> SessionInputs:
    price, given = np.array([10_000.0]), None if auction is None else np.array(auction)
    return SessionInputs(1, price, price, price, ONE, 0, None, np.zeros(1, np.int8),
                         volume=np.array([volume]), adv=np.array([10_000.0]),
                         adv_sessions=np.array([20], np.int64),
                         open_auction_volume=given)  # fmt: skip


def _fill(state: AccountState, session: SessionInputs) -> o.OrderEvent:
    result = step_session(state, session, SimConfig())
    return next(e for _, e in result.events if e.kind == "fill")


def test_an_open_fill_is_capped_by_the_auction() -> None:
    fill = _fill(_order(o.At.OPEN), _session([3_000.0]))
    assert (fill.qty, fill.capacity_bound_reason, fill.open_auction_null) == (
        300, "open_auction_volume", False)  # fmt: skip


def test_a_null_volume_is_no_block_where_the_auction_is_given() -> None:
    # 5.6.6 (decided 2026-12-10, #1154): the auction's term reads no session volume.
    fill = _fill(_order(o.At.OPEN), _session([3_000.0], volume=NAN))
    assert (fill.qty, fill.capacity_bound_reason) == (300, "open_auction_volume")


def test_a_null_cell_keeps_the_session_term_and_is_counted() -> None:
    fill = _fill(_order(o.At.OPEN), _session([NAN], volume=3_000.0))
    assert (fill.qty, fill.capacity_bound_reason, fill.open_auction_null) == (
        300, "bar_volume", True)  # fmt: skip
    # Counted also where nothing bound it: the fill read the session's volume in its place.
    whole = _fill(_order(o.At.OPEN), _session([NAN], volume=100_000.0))
    assert (whole.qty, whole.capacity_bound_reason, whole.open_auction_null) == (500, "adv", True)


def test_a_close_fill_does_not_read_the_auction() -> None:
    fill = _fill(_order(o.At.CLOSE), _session([3_000.0]))
    assert (fill.qty, fill.capacity_bound_reason, fill.open_auction_null) == (500, "adv", False)


def test_a_session_without_the_column_fills_as_before() -> None:
    fill = _fill(_order(o.At.OPEN), _session(None, volume=3_000.0))
    assert (fill.qty, fill.capacity_bound_reason, fill.open_auction_null) == (
        300, "bar_volume", False)  # fmt: skip


def test_the_orders_line_counts_the_auction_bound_open_fills() -> None:
    # #1154 Decisions 2 and 3: `ψ-bound fills` counts `bar_volume` alone; `auction-bound open
    # fills {o}/{n}` counts `open_auction_volume` of the open-phase fills, printed where the
    # run read the column, 0 included.
    steps = [step_session(_order(o.At.OPEN), _session([3_000.0]), SimConfig()),
             step_session(_order(o.At.OPEN), _session([NAN], volume=3_000.0), SimConfig()),
             step_session(_order(o.At.CLOSE), _session([3_000.0]), SimConfig())]  # fmt: skip
    result = SimResult(steps[-1].state, (1, 1, 1), tuple(steps), ("X",))
    found = _orders.counts(result, auction=True)
    assert (found["psi_bound_fills"], found["fills"]) == (1, 3)
    assert (found["auction_bound_open_fills"], found["open_fills"]) == (1, 2)
    assert found["open_auction_null_fills"] == 1  # 5.6.6's count, in the manifest alone
    assert "ψ-bound fills 1/3; auction-bound open fills 1/2 ·" in _orders.line(found, "KRW")
    plain = _orders.counts(result)
    assert "open_fills" not in plain
    assert "auction-bound" not in _orders.line(plain, "KRW")
    none = _orders.counts(SimResult(steps[1].state, (1,), (steps[1],), ("X",)), auction=True)
    assert "; auction-bound open fills 0/1 ·" in _orders.line(none, "KRW")


def test_the_sentences_say_the_auction_was_read() -> None:
    sim = {"withholding": None, "cash_rate_bps": 0, "capacity_basis": "lagged_adv",
           "volume_cap": "session"}  # fmt: skip
    said = _record.assumptions(sim, [], market="KR", auction=True)
    assert ("fill quantity capped by realized session volume (ex-post bound);"
            " opening-auction volume used for open fills") in said  # fmt: skip
    assert fill_cap_said(sim, short=True, auction=True) == (
        "fill qty capped by realized session volume (ex-post); open fills by opening-auction"
        " volume")  # fmt: skip
    # Under `"prior"` and without the column, the forms #1176 left.
    prior = sim | {"volume_cap": "prior"}
    assert fill_cap_said(prior, short=True, auction=True) == (
        'fill qty capped by past volume only (volume_cap = "prior")')  # fmt: skip
    assert fill_cap_said(sim, short=True) == "fill qty capped by realized session volume (ex-post)"


def _with_auction(root: Path, values: float | None) -> None:
    """`root`'s bars with an `open_auction_volume` column of `values` in every row (synthetic,
    spec 4.8), the hashes written again in place."""
    data = json.loads((root / "tds.json").read_text(encoding="utf-8"))
    for dataset in (d for d in data["datasets"] if d["name"] == "bars_1d"):
        for f in dataset["files"]:
            table = pq.read_table(part := root / f["path"])
            cells = pa.array([values] * table.num_rows, pa.float64())
            table = table.append_column("open_auction_volume", cells)
            pq.write_table(table, part)
            f.update(bytes=part.stat().st_size, rows=table.num_rows)
    (root / "tds.json").write_text(json.dumps(data), encoding="utf-8")
    write_hashes(root)


def _run(root: Path, at: str) -> dict[str, Any]:
    """A daily top-2 backtest of `root` filling at `at`, after the 20 sessions 5.6.6's ADV
    reads: its manifest."""
    strategy = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                           rebalance=nx.daily(), portfolio=nx.top(2))  # fmt: skip
    given = {"defaults": {"start": "2020-02-10", "end": "2020-02-14"},
             "data": {"path": str(root)}, "execution": {"at": at}}  # fmt: skip
    run = run_backtest(strategy, given, {})
    assert run.path is not None
    manifest: dict[str, Any] = json.loads((run.path / "manifest.json").read_text("utf-8"))
    return manifest


@pytest.mark.filterwarnings("ignore")  # the tiny package's data profile, no entry file
def test_a_run_says_the_auction_only_where_it_read_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    plain = make_snapshot(tmp_path / "plain", preset="tiny", markets=("KR",))
    given = make_snapshot(tmp_path / "given", preset="tiny", markets=("KR",))
    _with_auction(given, 1_234.0)
    read = _run(given, "open")
    assert FILL_CAP_AUCTION in read["assumptions"]
    orders = read["data"]["orders"]
    assert orders["open_fills"] == orders["fills"] > 0
    # Without the column, and in a close run, the record is as before (#1087).
    for manifest in (_run(plain, "open"), _run(given, "close")):
        assert FILL_CAP in manifest["assumptions"]
        assert FILL_CAP_AUCTION not in manifest["assumptions"]
        assert "open_fills" not in manifest["data"]["orders"]


def test_no_bars_files_hold_no_column(tmp_path: Path) -> None:
    # A manifest without a bars dataset, or with one of no files, reads no footer.
    for datasets in ([], [{"kind": "bars", "name": "bars_1d", "files": []}]):
        manifest = SimpleNamespace(data={"datasets": datasets}, root=tmp_path)
        snapshot = cast("Snapshot", SimpleNamespace(_manifest=manifest))
        assert _view._bars_hold(snapshot, _view.AUCTION) is False


def test_the_view_reads_the_column_only_where_the_bars_hold_it(tmp_path: Path) -> None:
    needed = CapabilityRequest(frozenset({"backtest"}))
    plain = make_snapshot(tmp_path / "plain", preset="tiny", markets=("KR",))
    given = make_snapshot(tmp_path / "given", preset="tiny", markets=("KR",))
    _with_auction(given, 1_234.0)
    for root, expected in ((plain, None), (given, 1_234.0)):
        opened = open_snapshot(DataConfig(path=root), required=needed)
        days = opened.calendar("KR").dates.astype("datetime64[D]").tolist()
        view = market_view(opened, "KR", days[0], days[-1], volume=True)
        inputs = Feed(view).inputs(view.first, AccountState.start(len(view.instruments), 1))
        if expected is None:
            assert (view.open_auction_volume, inputs.open_auction_volume) == (None, None)
            continue
        assert view.open_auction_volume is not None
        assert inputs.open_auction_volume is not None
        listed = view.obs_status[0] == 0
        assert (inputs.open_auction_volume[listed] == expected).all()
