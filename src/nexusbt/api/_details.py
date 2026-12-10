"""The details of a Run's first screen (spec 3.9, "The details print these lines, in this
order"; T3.13d, #920): `Run.details()` and what `nexusbt backtest … --full` prints after the
headline. Every line of the template is here, in its order, or is absent only where 3.9 says
the line is conditional; a place whose source is not built yet is printed in the not-built
form with its ticket (3.9, #858), and the headline's `lines not built` counts those of both
(rule 1). Read from the Run's `metrics`, manifest and folder; nothing is recomputed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from nexusbt.api import _orders
from nexusbt.api._headline import (
    FILL_CAP,
    FILL_CAP_AUCTION,
    FILL_CAP_PRIOR,
    NO_FILL_CAP,
    UNDER_ONE_YEAR,
    _name,
    _row,
    auction_read,
    costs_said,
    fill_cap_said,
    is_parity,
    not_built_places,
    under_a_year,
    withholding_said,
)
from nexusbt.api._text import count, decimals, figure, money, pct
from nexusbt.api._text import not_built as not_built_form
from nexusbt.research._metrics import Value

if TYPE_CHECKING:
    from nexusbt.api import Run

#: What each place waits for: its ticket, or the issue where none is cut (3.9 rule 3). `T3.13d`
#: is this ticket's own, for the lines a later piece of it builds.
WAITS = {
    "study": "T2.9", "costs": "T3.8", "benchmark": "T4.6", "cash": "T4.19", "gross": "T3.13b",
    "relative": "T4.12", "sensitivity": "T3.13b", "scenarios": "T3.13a", "family": "T2.9",
    "dividends": "T3.13d", "reconciled": "T3.13a",
}  # fmt: skip
#: The sentences `_record.assumptions` writes for what the details print in their own form.
_OWN = frozenset({
    "immediate settlement research model", "intraday sale proceeds usable from close phase",
    "longs fully cash-funded; no margin loan", "dividends pre-withholding", NO_FILL_CAP,
    FILL_CAP, FILL_CAP_PRIOR, FILL_CAP_AUCTION,
})  # fmt: skip
_CASH_RATE = "cash interest not booked"


def _later(place: str) -> str:
    return not_built_form(WAITS[place])


def _own_costs(manifest: Mapping[str, Any]) -> str:
    """The `execution` line's costs, as the headline says them (#1085 Decision 15)."""
    return costs_said(manifest) or _later("costs")


def _not_shown(manifest: Mapping[str, Any], later: str) -> str:
    """The cost-drag and sensitivity lines of a run with no costs of its own, under the
    profile `none` (3.9; #841, #1085 Decision 9); `later` where the user set costs."""
    if manifest["sim_config"].get("cost_profile") != "none" or is_parity(manifest["sim_config"]):
        return later
    booked = "statutory charges booked" in costs_said(manifest)
    why = "statutory charges only" if booked else "no costs booked"
    return f"not shown: no costs of your own were set ({why})"


def _dropped(data: Mapping[str, Any]) -> str:
    """` · dropped bars: unknown instrument {a}, not a session {b}`, only when not zero (4.4
    step 5, #866)."""
    names = {"unknown_instrument": "unknown instrument", "not_a_session": "not a session"}
    found: dict[str, int] = {}
    for row in data.get("dropped", []):
        found[row["cause"]] = found.get(row["cause"], 0) + row["count"]
    parts = [f"{names.get(c, c.replace('_', ' '))} {count(n)}" for c, n in sorted(found.items())]
    return f" · dropped bars: {', '.join(parts)}" if parts else ""


def _code(run: Run) -> str:
    """The git state the run kept in `source/git.json`: its head and whether it was clean."""
    if run.path is None:
        raise ValueError("details need the run's folder")
    kept = json.loads((run.path / "source" / "git.json").read_text(encoding="utf-8"))
    if not kept.get("head"):
        return "git none"
    return f"git {kept['head'][:7]} ({'dirty' if kept.get('status') else 'clean'})"


def _params(manifest: Mapping[str, Any]) -> str:
    given = manifest["params"]
    return ", ".join(f"{k}={given[k]}" for k in sorted(given)) or "none"


def _period(manifest: Mapping[str, Any], span: tuple[Any, Any]) -> str:
    resolved = manifest["resolved_defaults"]
    ccy = resolved["base_ccy"]
    setting = manifest["config"]["defaults.capital"]
    mark = " (default)" * (setting["place"] == "default")
    sleeves = "/".join(f"{m} {pct(w)}" for m, w in resolved["sleeves"].items())
    return (
        f"period {span[0].isoformat()} → {span[1].isoformat()} · segment {manifest['segment']}"
        f" · base {ccy} · capital {money(setting['value'], ccy)} {ccy}{mark}"
        f" · clock {resolved['clock']} · sleeves {sleeves}"
    )


def _markets(manifest: Mapping[str, Any]) -> str:
    said = {m: v["rules_pack"] for m, v in manifest["markets"].items()}
    return " · ".join(
        f"{m}: " + ("untested market rules" if pack == "untested" else f"rules {pack}")
        for m, pack in said.items()
    )


def _assumptions(manifest: Mapping[str, Any]) -> str:
    """3.9's `assumptions` line, the items a thin backtest has (5.6.11, 5.6.11a, #313): the
    cash item (a rate other than 0 is booked by nothing yet), dividends before or after
    withholding (#1083 Decision 7), and before tax, settlement, the fill cap, and what the
    data added (the calendar rows inferred from bar dates, the lots, the fallbacks, the probe
    the run did not make)."""
    sim = manifest["sim_config"]
    rate = sim["cash_rate_bps"]
    cash = "cash earns 0%" if not rate else f"cash {_later('cash')}"
    tax = "pre-tax" if manifest["config"]["taxes.profile"]["value"] == "none" else "taxes booked"
    withheld = withholding_said(dict.fromkeys(manifest["markets"], sim["withholding"]))
    capped = fill_cap_said(sim, short=True, auction=auction_read(manifest))
    own = [cash, withheld, tax, "immediate settlement", capped]
    gross = f"gross {_later('gross')}"
    said = manifest["assumptions"]
    # a preset run's cash sentence is not among `_OWN`, so it prints here (#923 Decision 2);
    # a run's costs are the `execution` line's
    own_too = {costs_said(manifest), withheld}
    extra = [s for s in said if s not in _OWN | own_too and not s.startswith(_CASH_RATE)]
    return "assumptions  " + " · ".join([*own, gross, *extra])


def _overridden(manifest: Mapping[str, Any]) -> str:
    """3.11: `overridden {n}: {key} {value} ({place}) over {value} ({place}) · …`."""
    found = manifest["config_overrides"]
    if not found:
        return "overridden   none"
    each = [
        f"{o['key']} {o['value']} ({o['place']}) over "
        + " over ".join(f"{r['value']} ({r['place']})" for r in o["replaced"])
        for o in found
    ]
    return f"overridden   {len(found)}: " + " · ".join(each)


def _checks(manifest: Mapping[str, Any]) -> list[str]:
    """3.9 `checks` (#920 Decision 8): where the run's `verify` level left rows unread
    (`data.unchecked`), `verify = {level} · rows not checked in {n} datasets ({names}) ·
    nexusbt doctor --full checks them`; the names are the first two in name order, then `, …`
    for a third or more. No line at `verify = full`, nor where nothing was left unchecked."""
    data = manifest["data"]
    if not data["unchecked"] or data["check_level"] == "full":
        return []  # `full` reads every row; the codes it still lists (T006, D003) are not rows
    names = data.get("unchecked_datasets")
    if not names:  # a run saved before the line, or a package with no row: nothing to name
        return []
    shown = ", ".join(names[:2]) + (", …" if len(names) > 2 else "")
    noun = "dataset" if len(names) == 1 else "datasets"
    return [
        f"checks       verify = {data['check_level']} · rows not checked in {len(names)} "
        f"{noun} ({shown}) · nexusbt doctor --full checks them"
    ]


def _table(got: Mapping[str, Value]) -> list[str]:
    """The metric table, the net column; the gross, per-sleeve and benchmark columns wait for
    their tickets, said once below it."""
    rows = [("CAGR", figure(got["cagr"])), ("vol", figure(got["volatility"])),
            ("Sharpe", figure(got["sharpe"], "dec2")),
            ("max drawdown", figure(got["max_drawdown"]))]  # fmt: skip
    return ["", f"{'':22}net", *(f"{name:<22}{text}" for name, text in rows)]


def _wide(label: str, text: str) -> str:
    """A row of the table-like part: its label in 22 columns, then its text."""
    return f"{label:<22}{text}"


def _turnover(turnover: Value, short: bool) -> str:
    if turnover.value is None:
        return _wide("turnover / year", figure(turnover))
    text = f"{decimals(turnover.value, 1)}x"
    return _wide("turnover / year", text + (" over the period (under one year, 5.7)" * short))


def lines(run: Run) -> list[str]:
    """The details, a line each (the table's rows are lines too), in 3.9's order."""
    manifest, metrics = run.manifest, run.metrics
    if manifest is None or metrics is None or run.path is None:
        raise ValueError("details need the manifest, the folder and the metrics of a backtest")
    names = ("period_return", "cagr", "volatility", "sharpe", "sharpe_se", "max_drawdown",
             "turnover")  # fmt: skip
    got = {n: _row(metrics, n) for n in names}
    span = (metrics.column("period_first")[0].as_py(), metrics.column("period_last")[0].as_py())
    short = got["cagr"].reason == UNDER_ONE_YEAR
    sessions = int(metrics.column("n_valid")[0].as_py())
    data = manifest["data"]
    sim = manifest["sim_config"]
    out = [
        f"{_name(manifest)}   run {run.run_id}   study: {_later('study')}",
        f"data {manifest['snapshot_id']}{_dropped(data)} · code {_code(run)}"
        f" · params {_params(manifest)}",
        _period(manifest, span),
        f"execution market at next {sim['at']} · costs {_own_costs(manifest)}"
        f" · markets {_markets(manifest)}",
        f"benchmark {_later('benchmark')} · portfolio weighting equal",
        _assumptions(manifest),
        _overridden(manifest),
        *_checks(manifest),
        *_table(got),
    ]
    if short:  # 3.9 rule 8: the form 5.7 gives under one year
        text = pct(got["period_return"].value or 0)
        under = f"return {text} {span[0].isoformat()} → {span[1].isoformat()}, not annualised"
        under += " · CAGR n/a (under one year)"
        under += f" · vol, Sharpe: under one year: {count(sessions)} sessions"
        out.append(_wide("under one year", under))
    out += [
        _wide("gross · benchmark", f"{_later('gross')} · {_later('benchmark')}"),
        _turnover(got["turnover"], under_a_year(span)),
        _wide("cost drag / year", _not_shown(manifest, _later("scenarios"))),
        _wide("cost sensitivity", _not_shown(manifest, _later("sensitivity"))),
        _wide("holdings (median)", _later("scenarios")),
        _wide("vs benchmark", _later("relative")),
        _wide("target gap (median)", _later("scenarios")),
        _wide("signal-weight corr", _later("scenarios")),
        "",
        _wide("exits while held", _later("scenarios")),
        _wide("hypothetical exits", _later("scenarios")),
        _wide("orders", _orders.line(data["orders"], manifest["resolved_defaults"]["base_ccy"])),
        _wide("dividends", _later("dividends")),
        _wide("PSR(0) / DSR / MinTRL", _later("scenarios")),
        _wide("family", _later("family")),
        f"evaluation research data · comparison set: {_later('family')}",
        f"warnings {count(len(run.warnings))} (run.warnings) · data fallbacks "
        f"{len(data['fallbacks'])} · reconciled: {_later('reconciled')}",
    ]
    return out


def details(run: Run) -> str:
    """`Run.details()`: the details block of 3.9."""
    return "\n".join(lines(run))


def not_built_count(run: Run) -> int:
    """The details' places printed in the not-built form, for the headline's count."""
    return sum(map(not_built_places, lines(run)))
