"""What a backtest records (5.7, 5.9.2, 6.3a; T3.13c, #919): `Run.metrics`, `metrics.json`
and the manifest's own fields. The decisions named are #919's. A field the spec lists that
the run does not compute is `null`, `diagnostics` an empty list, never "none" (18)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa

from nexusbt.accounting import _journal
from nexusbt.api._headline import (
    CASH_BELOW_ZERO,
    booked_costs,
    fill_cap_said,
    is_parity,
    statutory_said,
    withholding_said,
)
from nexusbt.api._knobs import KNOBS
from nexusbt.api._text import money
from nexusbt.config import _manifest_settings
from nexusbt.config._places import Place, _shared
from nexusbt.contracts import ID_COLUMN, LOCAL, ConfigError
from nexusbt.contracts._machine import names_this_machine
from nexusbt.research._metrics import ANNUAL

if TYPE_CHECKING:
    from nexusbt.accounting import AccountState
    from nexusbt.config import Config
    from nexusbt.execution import SimConfig, SimResult
    from nexusbt.research._metrics import Metrics

#: The six of 5.7, the Sharpe with its standard error (#919 Decisions, 5).
NAMES = ("period_return", "cagr", "volatility", "sharpe", "sharpe_se", "max_drawdown",
         "turnover")  # fmt: skip
#: 6.3a's columns, one row a number.
_ROWS = pa.schema([("role", pa.string()), ("method", pa.string()), ("series", pa.string()),
                   ("period_first", pa.date32()), ("period_last", pa.date32()),
                   ("metric", pa.string()), ("value", pa.float64()), ("status", pa.string()),
                   ("n_valid", pa.int64()), ("n_total", pa.int64()),
                   ("comparison_set", pa.string())])  # fmt: skip


def metric_table(found: Metrics, valued: int) -> pa.Table:
    """`Run.metrics` of a linear run over `valued` valuation dates (16): a figure that is
    not there has its reason in `status` (6.3a)."""
    shared = {"role": "primary", "method": "linear", "series": "linear",
              "period_first": found.first, "period_last": found.last,
              "n_valid": len(found.returns), "n_total": valued - 1,
              "comparison_set": None}  # fmt: skip
    rows = [shared | {"metric": n, "value": v.value, "status": v.reason}
            for n in NAMES for v in [getattr(found, n)]]  # fmt: skip
    return pa.Table.from_pylist(rows, schema=_ROWS)


def metrics_document(found: Metrics, assumptions: Sequence[str]) -> dict[str, Any]:
    """`metrics.json` of a linear run: each metric as its value and status (16), and 6.3a's
    blocks; a run with no reference has no `primary` block."""
    figures = {}
    for name in NAMES:
        value = getattr(found, name)
        figures[name] = {"value": value.value, "status": value.reason}
        if name in ("volatility", "sharpe") and found.label:
            figures[name]["label"] = found.label
        if name == "turnover" and found.under_one_year:
            figures[name]["label"] = "over the period"  # a sum, not a year's
    period = [found.first.isoformat(), found.last.isoformat()]
    context = {"method": "linear", "primary": "metrics", "reference": None,
               "primary_period": period, "reference_period": None, "exposure": None,
               "comparison_set": None, "is_scores": None}  # fmt: skip
    provenance = {"exposure": None, "preregistration": None, "approximations": None,
                  "assumptions": list(assumptions)}  # fmt: skip
    return {"metrics": figures, "evaluation_context": context, "diagnostics": [],
            "provenance": provenance}  # fmt: skip


def end_of_run(done: SimResult, calendar: Sequence[dt.date]) -> dict[str, Any]:
    """5.6.14's listing, at the top level of `metrics.json` (17): what is still open or owed
    at the run's end. A receivable's pay session is written as its date in `calendar`, the
    market's, `null` where it lies past it."""
    owed = [{ID_COLUMN: row[ID_COLUMN], "amount_minor": row["amount_minor"],
             "pay_date": calendar[t].isoformat() if t < len(calendar) else None}
            for row in done.unpaid_receivables for t in [row["pay_session"]]]  # fmt: skip
    return {"final_open_orders": done.final_open_orders, "unpaid_receivables": owed,
            "pending_entitlements": done.pending_entitlements}  # fmt: skip


def _shown(key: str, value: Any, default: Any = None) -> Any:
    """`value` as a file that may be shared writes it: masked as `config` is (5.9.2; #919
    Decisions, 11 and 15). `key` is the setting's `table.key`, where one gives the value."""
    return _shared(key, value, Place.DEFAULT, default)


def availability_policy(policies: Mapping[str, Any] | None) -> str | None:
    """`DecisionContext.availability_policy` (5.1.3; #1036 Decisions, 6): the package's
    `policies.availability_default`, null where it declares none. `decisions.parquet` is a
    shareable file, so it is masked as `policies.snapshot` is; a value that is no text, which
    `tds.json`'s schema does not forbid, is written as JSON."""
    declared = (policies or {}).get("availability_default")
    if declared is None:
        return None
    shown = _shown("policies.snapshot", declared)
    return shown if isinstance(shown, str) else json.dumps(shown, ensure_ascii=False)


def _scalar(value: object) -> Any:
    """What JSON does not hold: a NumPy number or string is its own value. Anything else is
    refused, since what the masking cannot read it cannot mask."""
    if isinstance(value, np.generic):
        found = value.item()
        if isinstance(found, bool | int | float | str):
            return found
    raise TypeError(f"a parameter of type {type(value).__name__} cannot be recorded")


def sim_config(knobs: SimConfig, config: Config, market: str) -> dict[str, Any]:
    """The manifest's `sim_config`: every knob of appendix C, as JSON holds it. Two are the
    settings' values, which the loop is not given (`_knobs`): the targets' `tiebreak`, and
    `cash_rate_bps`, so that a change of either is a change of the record (appendix C)."""
    rate = config.values["account"]["cash_rate_bps"]
    given = {"tiebreak": config.values["portfolio"]["tiebreak"],
             "cash_rate_bps": rate.get(market, 0) if isinstance(rate, dict) else rate}  # fmt: skip
    found = json.loads(json.dumps(dataclasses.asdict(knobs) | given))
    keys = {field: key for key, field in KNOBS.items()}
    plain = type(knobs)()
    return {f: _shown(keys.get(f, f), v, getattr(plain, f)) for f, v in found.items()}


#: A path's mark anywhere in a sentence: a separator, a `~`, or a name that ends as a data
#: file's does. No word is cut out first, so no mark around one can hide it.
_IN_A_SENTENCE = re.compile(r"[/\\~]|\.(csv|parquet)(?![^\W_])", re.IGNORECASE)


TIMES = chr(0xD7)  # the multiplication sign of a line `{code} {TIMES}{count}` (3.9)


def run_warnings(
    opened: Mapping[str, int], said: Sequence[str]
) -> tuple[dict[str, int], list[str]]:
    """3.9, 6.6 (c), #920 decision 7: the run's warnings. `data.warnings` is the open's count per
    code plus, for each code the run said (`said`, its `{code} {what}` lines: E30, E28), one
    for each of its lines; the manifest's `warnings` list is a line of the code, a space, the
    multiplication sign U+00D7 and the count for each code the open counted, in code order,
    then the lines said. The store adds its own lines before them at the seal."""
    counts = dict(opened) | dict(Counter(line.split(" ", 1)[0] for line in said))
    return counts, [f"{c} {TIMES}{n}" for c, n in sorted(opened.items())] + list(said)


def _line(text: str) -> str:
    """A sentence of the data's, masked whole where it has a path's mark (33) or one of this
    machine's names (#1003 Decisions 2 to 4)."""
    return LOCAL if _IN_A_SENTENCE.search(text) or names_this_machine(text) else text


def _one_each(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A table read back from JSON, at any depth: E16 where two of its names were written
    alike, since JSON's reader would keep the last one alone."""
    found = dict(pairs)
    if len(found) != len(pairs):
        names = [name for name, _ in pairs]
        twice = next(n for n in names if names.count(n) > 1)
        raise ConfigError(
            what=f"params: two names are written alike, {twice!r}", where="argument params",
            why="the manifest's params is a table of names as JSON writes them (5.9.2)",
            fix="give each parameter, and each entry of its tables, its own name",
            more="spec 5.9.2", layer="config — argument params",
        )  # fmt: skip
    return found


def masked_text(value: Any) -> Any:
    """A block of the manifest that holds the package's own words, such as a calendar's
    `source`, which a producer writes freely (TDS 5.4): each string as a sentence of the
    data's is (33), and the whole table where a name in it has a path's mark (15). A
    shareable file holds no path of this machine (5.9.2)."""
    if isinstance(value, Mapping):
        if any(_line(str(name)) != str(name) for name in value):
            return LOCAL
        return {name: masked_text(held) for name, held in value.items()}
    if isinstance(value, list | tuple):
        return [masked_text(held) for held in value]
    return _line(value) if isinstance(value, str) else value


def delisting_policies(
    ids: Mapping[str, int], ends: Mapping[str, int]
) -> tuple[dict[str, Any] | None, list[str]]:
    """The manifest's `policies.delisting`, each policy id the run's held exits took with its
    usage count, `engine_assumption` the engine's (5.6.13, #1084 Decisions, 3; None where none
    took one), masked as the package's words are; and one `assumptions` sentence for each end
    of a range the engine assumed (Decisions, 2)."""
    assumed = {"ret_lo": -1, "ret_hi": 0}
    said = [f"held exits valued at the engine's assumed {end} = {assumed[end]}, not a"
            f" producer's: {n}" for end, n in sorted(ends.items())]  # fmt: skip
    used = masked_text({"policy_ids": dict(sorted(ids.items()))}) if ids else None
    return used, said


def rights_lapsed(state: AccountState, currency: str, minor_unit: int) -> list[str]:
    """The `assumptions` sentence of the rights that lapsed (5.6.12, A-15; #1084): how many
    `rights_lapsed` rows the run has and the sum of their estimated values, and how many of
    them have none, their price factor null; no sentence where none lapsed."""
    rows = state.journal_kind == _journal.KINDS.index("rights_lapsed")
    if not (n := int(rows.sum())):
        return []
    value = int(state.journal_amount_minor[rows].sum()) / 10**minor_unit
    said = (f"rights of rights offerings lapsed ([corporate_actions] rights = 'lapse'): {n},"
            f" estimated value {money(value, currency)} {currency}")  # fmt: skip
    if unknown := int(np.isnan(state.journal_amount_unrounded[rows]).sum()):
        said += f", estimated value unknown: {unknown}"
    return [said]


def masked_sources(sources: Sequence[str | None]) -> list[str | None]:
    """A calendar's `source` values as `markets.<market>.calendar_sources` keeps them: each
    masked as `masked_text` does, then distinct and sorted again, since two masked values can
    be one (5.9.2; #1002, #1003)."""
    return sorted({masked_text(s) for s in sources}, key=lambda s: (s is None, s or ""))


def _finite(value: Any) -> bool:
    if isinstance(value, dict | list):
        return all(map(_finite, value.values() if isinstance(value, dict) else value))
    return not isinstance(value, float) or math.isfinite(value)


def _refuse_non_finite(what: str, where: str, value: Any) -> None:
    """E16 before the run for a NaN or an infinity, which JSON does not hold: the manifest
    would fail only as it is written, after the run (#919, the note from #998)."""
    if not _finite(value):
        raise ConfigError(
            what=f"{what} = {value!r} is not made of finite numbers", where=where,
            why="the manifest records it as JSON, which holds no NaN or infinity (5.9.2)",
            fix="give finite numbers", more="spec 5.9.2", layer=f"config — {where}",
        )  # fmt: skip


def assumptions(
    sim: Mapping[str, Any], data: Sequence[str], *, market: str, user_functions: int = 0,
    limits: bool = True, statutory: str | None = None, auction: bool = False,
) -> list[str]:  # fmt: skip
    """The sentences true of this run (19) in `market`; `data` are the open's, the calendar's
    and the lots', each masked where it holds a path (33). With user functions, one says they
    were not probed for look-ahead (34). The withholding's is #1083 Decision 7's. A market
    whose rules pack has no `price_limits` (`limits` false) says so (3.9 (5), #1086). The
    costs' is `booked_costs`, with `statutory` (`statutory_said`'s; not given, no rate read).
    The fill cap's is 5.6.6's sentence, the `zipline` preset's same-bar cap's too (#1171
    Decisions, 1), its opening-auction form where the bars hold `open_auction_volume`
    (`auction`, #1154), or `no fill cap` where no cap acts (`fill_cap_said`)."""
    parity = is_parity(sim)
    said = ["immediate settlement research model",
            "intraday sale proceeds usable from close phase",
            CASH_BELOW_ZERO if parity else "longs fully cash-funded; no margin loan",
            withholding_said({market: sim["withholding"]})]  # fmt: skip
    if statutory is None:
        statutory = statutory_said(sim, market, None, ())
    said += [fill_cap_said(sim, auction=auction), booked_costs(sim, statutory)]
    if not limits:
        rest = "; LULD bands and circuit breakers not simulated" if market == "US" else ""
        said.append(f"price limits not modelled ({market}: none in rules pack{rest})")
    if rate := sim["cash_rate_bps"]:
        said.append(f"cash interest not booked; cash_rate_bps {rate:g} is the Sharpe's rf only")
    if user_functions:
        said.append("user functions were not probed for look-ahead: the truncation probe is"
                    " not built yet (T6.9)")  # fmt: skip
    return [*said, *map(_line, data)]


def manifest_fields(
    config: Config, sim: Mapping[str, Any], market: str, params: Mapping[str, Any],
    snapshot_policies: Mapping[str, Any] | None, *, user_functions: int = 0,
) -> dict[str, Any]:  # fmt: skip
    """The fields of 5.9.2 a backtest of one market adds to a run's. Its one sleeve holds all
    the capital, whatever the universe of `[defaults]`. The scenarios of 5.6 are not run, and
    the manifest says what they wait for (20). The package's own policy names stay under
    `snapshot`, as given: the engine's share a name with them (30); a string of a path's
    shape among them is masked as in `config` (33). `corporate_actions` is written only for
    a `decimal_ratio` of "literal", which 3.11 has recorded there (32). E16 for a parameter,
    a knob or one of the data's policies that holds a number JSON cannot (the settings are
    checked as they are read), and for two names in `params`, at any depth, that it writes
    alike: a run builds these fields before it starts."""
    sleeves = {market: 1.0}
    # as JSON holds them, tuples as lists, so that the masking reads every string in them
    written = json.dumps(dict(params), default=_scalar)
    held = json.loads(written, object_pairs_hook=_one_each)
    policies = json.loads(json.dumps(dict(snapshot_policies or {})))
    for what, where, table in (("params: ", "argument params", held),
                               ("the knob ", "sim_config", sim),
                               ("the data's policy ", "tds.json policies", policies)):  # fmt: skip
        for name, value in table.items():
            _refuse_non_finite(f"{what}{name}", where, value)
    literal = sim["decimal_ratio"] == "literal"
    scenarios: dict[str, Any] = {"run": False, "waits_for": "T3.13b"}
    if config.values["defaults"]["preset"] == "zipline":  # off, and waits for none (#923, 8)
        scenarios = {"run": False, "value": "off", "place": "preset"}
    engine = {"fill_model": sim["fill_model"], "settlement": sim["settlement"],
              "cost_model": None, "cost_table_sha256": None, "delisting": None,
              "dividends": None,
              "corporate_actions": {"decimal_ratio": "literal"} if literal else None}  # fmt: skip
    unmade = ("segments_touched", "candidate_key", "observation_id", "cohort_sha256",
              "study_id", "trial_counts")  # fmt: skip
    return {
        "annualisation": ANNUAL, "clock": config.resolved["clock"], "sleeves": sleeves,
        "resolved_defaults": dict(config.resolved) | {"sleeves": sleeves},
        "segment": config.values["split"]["default_segment"],
        "params": _shown("params", held),  # as one table: a name may be the path
        "scenarios": scenarios,
        "checks": {"truncation_probe": {  # 6.5's, whatever `config` says of it (34)
            "run": False, "user_functions": user_functions,
            "waits_for": "T6.9" if user_functions else None}},
        "policies": engine | {"snapshot": _shown("policies.snapshot", policies)},
        "sim_config": dict(sim), **_manifest_settings(config), **dict.fromkeys(unmade),
    }  # fmt: skip
