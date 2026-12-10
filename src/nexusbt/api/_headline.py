"""The headline of a Run's first screen (spec 3.9; T3.13d, #920; #870, #901): what a person
reads first. It repeats numbers the Run holds (`metrics`, the manifest, `decisions.parquet`) and
adds none, except those 3.9 names: the run's years and decisions, the Sharpe's standard error
and `lines not built`. A place whose source is not built yet is printed in the not-built form,
never left out (3.9, #858)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.parquet as pq

from nexusbt.api._text import count, decimals, figure, money, not_built
from nexusbt.contracts import STATUTORY
from nexusbt.execution._knobs import PRESET_COSTS
from nexusbt.research._metrics import ONE_YEAR, YEAR_DAYS, Value

if TYPE_CHECKING:
    from nexusbt.api import Run

#: 3.9, the simulated-result line (the owner, 2026-11-25, #764): always, with no setting that
#: turns it off.
SIMULATED = (
    "simulated from past data: no trade was actually executed, and this result is no statement"
    " that the same result will recur"
)
#: What each place of the headline waits for (3.9 rule 3): its ticket, or the issue where none
#: is cut. `costs`: a manifest that does not say what the run booked.
WAITS = {
    "benchmark": "T4.6", "excess": "T4.12", "psr": "T3.13a", "family": "#860", "luck": "#860",
    "costs": "T3.8", "break_even": "#841",
}  # fmt: skip
UNDER_ONE_YEAR = "under one year"  # the CAGR row's status where #919's metrics switch (5.7)
_PAD = " " * 10
#: 5.6.15's report header line, and its two texts (decision 2026-12-05, #923).
PARITY = "parity preset (not a realistic model)"
CASH_BELOW_ZERO = "cash may go below 0 (parity preset)"
#: The `costs` place under the profile `none` (3.9 rule 3, #1085 Decision 2).
OWN_NONE = "own costs not set"
#: 5.6.11's header sentence of a run with 0 withholding in every market.
WITHHELD_NONE = "dividends pre-withholding"
#: The fill cap's place (3.9 rule 5): 5.6.6's assumption sentence under the default cap, the
#: manifest's, and the session form of 3.9's templates for it, which the headline's `assumed`
#: and the details' `assumptions` print, the `zipline` preset's same-bar cap's too (#1171
#: Decisions, 1); `no fill cap` where no cap acts (#901). Under `volume_cap = "prior"`, the
#: prior forms (5.6.6, #1154).
FILL_CAP = ("fill quantity capped by realized session volume (ex-post bound); full-session"
            " volume used for open fills")  # fmt: skip
FILL_CAP_SHORT = "fill qty capped by realized session volume (ex-post)"
FILL_CAP_PRIOR = "fill quantity capped by past volume only"
FILL_CAP_PRIOR_SHORT = 'fill qty capped by past volume only (volume_cap = "prior")'
#: The session forms where the run read the bars' `open_auction_volume` (5.6.6, 3.9; #1154).
FILL_CAP_AUCTION = ("fill quantity capped by realized session volume (ex-post bound);"
                    " opening-auction volume used for open fills")  # fmt: skip
FILL_CAP_AUCTION_SHORT = f"{FILL_CAP_SHORT}; open fills by opening-auction volume"
NO_FILL_CAP = "no fill cap"


def auction_read(manifest: Mapping[str, Any]) -> bool:
    """Whether the run read the bars' `open_auction_volume`: its manifest says so in 5.6.6's
    sentence, which `_record.assumptions` writes (#1154)."""
    return FILL_CAP_AUCTION in manifest.get("assumptions", ())


def is_parity(sim: Mapping[str, Any]) -> bool:
    """Whether the run is the `zipline` preset's: only the preset names its fill model."""
    return bool(sim.get("fill_model") == "zipline-close-v1")


def slippage_only(sim: Mapping[str, Any]) -> str:
    """What a preset run books: its slippage and its commission, named as the setting spells
    it, and no statutory charge (5.6.15; #1085 Decisions 5 and 15)."""
    commission = f"commission {PRESET_COSTS}"
    return f"slippage {sim['slippage_bps']:g} bp · {commission} · no statutory charges included"


def statutory_said(sim: Mapping[str, Any], market: str, rates: npt.NDArray[np.float64] | None,
                   sessions: Sequence[dt.date]) -> str:  # fmt: skip
    """The `costs` place's statutory part (3.9 rule 3; #1085 Decisions 2, 10 and 13), from the
    rates the loop read, (`sessions`, instruments, `STATUTORY`): `booked ({which})`, each
    (side, component) that holds a rate named `{market} sale tax`, `sale fee`, `buy tax` or
    `buy fee` once; `booked {y1}-{y2} only (rest unverified)` where some session has none;
    `not booked (…)` where no session has one, or the switch is off (on by default)."""
    if not sim.get("statutory", True):
        return "not booked ([costs] statutory = false)"
    if rates is None or not rates.any():
        return "not booked (no verified row)"
    held = rates.any(axis=(1, 2))
    if not held.all():
        years = [d.year for d, h in zip(sessions, held, strict=True) if h]
        return f"booked {min(years)}-{max(years)} only (rest unverified)"
    names = [f"{market} {'sale' if side == 'sell' else 'buy'} {'tax' if part == 'tax' else 'fee'}"
             for col, (side, part) in enumerate(STATUTORY) if rates[:, :, col].any()]  # fmt: skip
    return f"booked ({', '.join(names)})"


def booked_costs(sim: Mapping[str, Any], statutory: str) -> str:
    """What the run books, for the manifest's `assumptions`, which the `costs` place reads: a
    preset run's slippage; else the profile, `own costs not set` under `none` or the user's
    `bps` (buy, sell), with `statutory`, `statutory_said`'s (3.9 rule 3; #1085 Decision 2)."""
    if is_parity(sim):
        return slippage_only(sim)
    own = OWN_NONE
    if sim.get("cost_profile") == "bps":
        own = f"your bps({sim['bps']['buy']:g}, {sim['bps']['sell']:g})"
    return f"{own} · statutory charges {statutory}"


def costs_said(manifest: Mapping[str, Any]) -> str:
    """The run's `booked_costs`, as its manifest's `assumptions` holds it; "" where none does."""
    sim = manifest["sim_config"]
    if is_parity(sim):
        return slippage_only(sim)
    opens = (OWN_NONE, "your ")
    return next((s for s in manifest.get("assumptions", ()) if s.startswith(opens)), "")


def _later(place: str) -> str:
    return not_built(WAITS[place])


def _decisions(path: Path) -> int:
    """The decisions of the run's schedule, one a row of `decisions.parquet` (3.9, #1058): one
    that selected nothing, which `targets.parquet` does not name, is counted too."""
    return int(pq.read_metadata(path / "decisions.parquet").num_rows)


def _name(manifest: Mapping[str, Any]) -> str:
    entry = (manifest.get("source") or {}).get("entry")
    return Path(entry).stem if entry else "interactive"


def _asked(config: Mapping[str, Any], span: tuple[Any, Any]) -> str:
    """Where the period a person asked for differs from the one valued (#920 Decision 3, the
    owner, 2026-12-02): ` · asked from {start}`, ` · asked to {end}`, or ` · asked {start} →
    {end}` when both differ, from the resolved `defaults.start` and `defaults.end`. A date no
    one gave (its place is `default`, or it is the word `start` or `latest`) asked for nothing."""
    given = {}
    for key, valued in (("start", span[0]), ("end", span[1])):
        entry = config[f"defaults.{key}"]
        day = entry["value"]
        if entry["place"] != "default" and day not in ("start", "latest") and day != str(valued):
            given[key] = day
    if len(given) == 2:
        return f" · asked {given['start']} → {given['end']}"
    return "".join(f" · asked {word} {given[key]}" for key, word in
                   (("start", "from"), ("end", "to")) if key in given)  # fmt: skip


def _first(manifest: Mapping[str, Any], span: tuple[Any, Any], decisions: int) -> str:
    """`{name} · {start} → {end} ({years} y, {n} decisions) · capital {amount} {ccy}`: the
    capital is the resolved `defaults.capital`, marked where its place is `default`
    (#920 Decision 1; the owner, 2026-12-02)."""
    first, last = span
    ccy = manifest["resolved_defaults"]["base_ccy"]
    setting = manifest["config"]["defaults.capital"]
    mark = " (default)" * (setting["place"] == "default")
    shape = f"{(last - first).days / YEAR_DAYS:.1f} y, {count(decisions)} decisions"
    shape += _asked(manifest["config"], span)
    capital = f"capital {money(setting['value'], ccy)} {ccy}{mark}"
    return f"{_name(manifest)} · {first.isoformat()} → {last.isoformat()} ({shape}) · {capital}"


def _unit(text: str, unit: str) -> str:
    """A unit belongs to a number: `4.1%/yr geom`; a place not built yet has none, so it reads
    `n/a (not built yet; …)` and not `n/a (…)/yr geom`."""
    return text if text.startswith("n/a") else text + unit


def not_built_places(text: str) -> int:
    """The places of `text` printed in the not-built form (3.9 rule 1's `lines not built`)."""
    return text.count("not built yet")


def _return_and_trust(got: Mapping[str, Value], span: tuple[Any, Any], sessions: int) -> list[str]:
    """`return`, `trust` and `costs`' turnover (3.9 rules 3, 4 and 8): under one year the
    period's return stands in the CAGR, the benchmark and the excess are of the period, and
    `trust` names the sessions."""
    short = got["cagr"].reason == UNDER_ONE_YEAR
    benchmark = _later("benchmark")
    fall = f"max drawdown {figure(got['max_drawdown'])}"
    if short:
        text = f"{span[0].isoformat()} → {span[1].isoformat()}, not annualised"
        over = f"benchmark {benchmark}, excess {_unit(_later('excess'), ' over the period')}"
        made = f"{figure(got['period_return'])} {text} · {over} · {fall}"
    else:
        over = f"benchmark {benchmark}, excess {_unit(_later('excess'), '/yr geom')}"
        made = f"CAGR {figure(got['cagr'])} ({over}) · {fall}"
    sharpe = f"Sharpe {figure(got['sharpe'], 'dec2')} ± {figure(got['sharpe_se'], 'dec2')}"
    label = f" · under one year: {count(sessions)} sessions" * short
    family = f"candidates in the family: {_later('family')}"
    return [
        f"return    {made}",
        f"trust     {sharpe} (IID-based){label} · PSR(0) {_later('psr')} · {family}",
        f"{_PAD}luck: {_later('luck')} · evaluation research data",
    ]


def under_a_year(span: tuple[Any, Any]) -> bool:
    """3.9 rule 8: no figure per year where the run's span is under a year, as the metrics
    reckon it (`ONE_YEAR` calendar days), one valuation date included and whatever the CAGR
    says (a ruined run's is `ruin`, not `under one year`): the turnover is then the period's,
    never `/yr` (#920 Cases to cover 1)."""
    days: int = (span[1] - span[0]).days
    return days < ONE_YEAR


def _costs(turnover: Value, short: bool, booked: str = "") -> list[str]:
    """`booked` is what the run booked, `costs_said`'s; a manifest without it, not built."""
    if turnover.value is None:
        traded = f"turnover {figure(turnover)}"
    else:
        unit = "x over the period" if short else "x/yr"
        traded = f"turnover {decimals(turnover.value, 1)}{unit}"
    return [
        f"costs     {booked or _later('costs')} · {traded}",
        f"{_PAD}break-even: {_later('break_even')}",
    ]


def withholding_said(rates: Mapping[str, Any]) -> str:
    """5.6.11, #1083 Decision 7: with 0 in every market, "dividends pre-withholding";
    otherwise "dividends after withholding (KR 15.4%, US 15%)", each market whose rate is not
    0 in the order of the codes, its rate a percentage of the value as written."""
    taken = [f"{m} {_percent(r)}%" for m, r in sorted(rates.items()) if r]
    return f"dividends after withholding ({', '.join(taken)})" if taken else WITHHELD_NONE


def fill_cap_said(sim: Mapping[str, Any], *, short: bool = False, auction: bool = False) -> str:
    """The fill cap's place: 5.6.6's sentence where the default cap acts
    (`capacity_basis = lagged_adv`; #1087 Decisions, 2) or the `zipline` preset's same-bar cap
    does (`same_bar_volume`, the fill bar's own volume; #1171 Decisions, 1), its prior form
    under `volume_cap = "prior"` (#1154), its opening-auction form where the default cap read
    the bars' `open_auction_volume` (`auction`; #1154), or `short` the first screen's form of
    it (3.9); else `no fill cap`. A record from before `volume_cap` has none: the session
    form."""
    if sim["capacity_basis"] not in ("lagged_adv", "same_bar_volume"):
        return NO_FILL_CAP
    if sim["capacity_basis"] == "lagged_adv" and sim.get("volume_cap") == "prior":
        return FILL_CAP_PRIOR_SHORT if short else FILL_CAP_PRIOR
    if sim["capacity_basis"] == "lagged_adv" and auction:
        return FILL_CAP_AUCTION_SHORT if short else FILL_CAP_AUCTION
    return FILL_CAP_SHORT if short else FILL_CAP


def _percent(rate: float) -> str:
    """0.154 as `15.4`, 0.15 as `15`: the decimal written, not the float's product."""
    return format((Decimal(str(rate)) * 100).normalize(), "f")


def _assumed(sim: Mapping[str, Any], markets: Mapping[str, Any], auction: bool = False) -> str:
    """3.9 rule 5: the order and its fill time, settlement, dividends and the fill cap, in
    the run's `markets`. The thin backtest takes no other settlement (E18 before the run), so
    a run that says otherwise is a bug, not a line to print."""
    if sim["settlement"] != "immediate":
        raise NotImplementedError("the headline of a run with settlement")
    order = f"market at next {sim['at']}"
    withheld = withholding_said(dict.fromkeys(markets, sim["withholding"]))
    capped = fill_cap_said(sim, short=True, auction=auction)
    return f"assumed   {order} · immediate settlement · {withheld} · {capped}"


def _data(manifest: Mapping[str, Any]) -> str:
    """`data` line: the snapshot, the run's warnings, the rows the blocks left out
    (4.4 step 5), and `delisted {d} of {u} in the period` (rule 11), zero included."""
    data = manifest["data"]
    warned = len(manifest.get("warnings") or ())  # `Run.warnings`, one line each (3.9)
    dropped = sum(r["count"] for r in data.get("dropped", []))
    overridden = len(manifest["config_overrides"])
    extra = f" · overridden {overridden}" * bool(overridden)
    bad = sum(r["count"] for r in data.get("no_price", []))  # 3.9 rule 10: only when not zero
    unpriced = f" · prices not positive {count(bad)}" * bool(bad)
    gone = data["delisted_in_period"]  # always written, zero included (5.7, #1017)
    delisted = f"delisted {count(gone['delisted'])} of {count(gone['universe'])} in the period"
    return (
        f"data      {manifest['snapshot_id']} · warnings {count(warned)} · rows dropped "
        f"{count(dropped)}{unpriced} · {delisted}{extra}"
    )


def _row(metrics: pa.Table, name: str) -> Value:
    """A row of `Run.metrics` (6.3a): its value, or the status that says why it has none."""
    row = next(r for r in metrics.to_pylist() if r["metric"] == name)
    return Value(row["value"], row["status"])


def headline(run: Run, details_not_built: int = 0) -> str:
    """3.9's headline block. `details_not_built` is the count of not-built places in the
    details; `lines not built` counts both (rule 1). A run with no manifest, folder or metrics
    is not a backtest's."""
    manifest, path, metrics = run.manifest, run.path, run.metrics
    if manifest is None or path is None or metrics is None:
        raise ValueError("a headline needs the manifest, the folder and the metrics of a backtest")
    span = (metrics.column("period_first")[0].as_py(), metrics.column("period_last")[0].as_py())
    names = ("period_return", "cagr", "sharpe", "sharpe_se", "max_drawdown", "turnover")
    got = {n: _row(metrics, n) for n in names}
    sessions = int(metrics.column("n_valid")[0].as_py())
    sim = manifest["sim_config"]
    booked = costs_said(manifest)
    body = [
        *_return_and_trust(got, span, sessions),
        *_costs(got["turnover"], under_a_year(span), booked),
        _assumed(manifest["sim_config"], manifest["markets"], auction_read(manifest)),
        _data(manifest),
    ]
    built = sum(map(not_built_places, body)) + details_not_built
    body[-1] += f" · lines not built {built}"
    first = _first(manifest, span, _decisions(path))
    last = "details   run.details() · nexusbt backtest … --full"
    parity = [PARITY] * is_parity(sim)
    return "\n".join([first, SIMULATED, *parity, "", *body, last])
