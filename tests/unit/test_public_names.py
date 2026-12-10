"""Spec 2.4: every name of the "Public interface" column, importable from its module.

The names are copied from the 2.4 table (#61); `api` is "the functions of 3.8",
the top-level `nx.<name>(...)` lines. A function's body is
`NotImplementedError` until its own ticket; a test that calls one sees it.
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable
from pathlib import Path

import pytest

PUBLIC = {
    "nexusbt_tds": "check read_manifest value_hash semantic_hash import_csv build_manifest"
    " PROFILES SCHEMAS CheckResult ProfileStatus Manifest",
    "nexusbt.contracts": "ID_COLUMN ENGINE_COLUMNS Unit Currency Phase RUN_SCHEMA EVENTS_SCHEMA"
    " CHECKPOINT_SCHEMA NexusBTError FactorFrame TargetFrame TargetState DecisionGrid"
    " DecisionContext DecisionInputs SchemaRegistry ResolvedActions SessionInputs MarketView"
    " EventSink DelistingPolicy RightsPolicy UnsupportedPolicy DecimalRatioPolicy"
    " BonusSharesTradablePolicy UnknownInclusionPolicy"
    " VerifyPolicy PinsPolicy FallbacksPolicy TiebreakPolicy BandEntriesPolicy AccountTypePolicy"
    " OrderTypePolicy ExecutionAtPolicy BandModePolicy LimitFillPolicy UnknownTradabilityPolicy"
    " VolumeCapPolicy"
    " CostProfilePolicy TaxesProfilePolicy TaxesPayPolicy TaxesBasisPolicy LabelEntryPolicy"
    " EvaluateTargetPolicy RoundingModePolicy",
    "nexusbt.config": "load_config Config",
    "nexusbt.data": "open_snapshot Snapshot",
    "nexusbt.pipeline": "Term Factor Filter Classifier Pipeline Price Meta"
    " factor filter classifier factors graph_hash static_check",
    "nexusbt.compute": "compute ComputePolicy TermCache",
    "nexusbt.portfolio": "build_targets PortfolioRule",
    "nexusbt.risk": "RiskRule none Sizer",
    "nexusbt.accounting": "AccountState apply_session_start value bridge",
    "nexusbt.execution": "simulate step_session SimConfig",
    "nexusbt.research": "forward_labels factor_stats psr dsr min_trl pbo_cscv bhy_adjust"
    " lo_sharpe newey_west_t signal_weight_corr Segments TrialRegistry probe_truncation"
    " probe_start LabelFrame EvalConfig",
    "nexusbt.artifacts": "RunStore RunTxn Index BookStore BookTxn derive_tables render_report",
    "nexusbt.api": "evaluate backtest screen live fill reconcile sweep compare explain check"
    " describe runs rerun book override record_fills cash_flow preregister config open"
    " run_pipeline",
}

#: Classes whose public members are stubs too, each called through the class.
STUB_CLASSES = [
    "nexusbt.data.Snapshot",
    "nexusbt.artifacts.BookStore",  # RunStore and RunTxn landed with T1.14a (#247)
]
#: Functions whose ticket has landed: no longer stubs (T0.13a, #51; T0.5a, #53).
BUILT = {
    "nexusbt_tds.read_manifest",
    "nexusbt_tds.check",
    "nexusbt_tds.value_hash",
    "nexusbt_tds.semantic_hash",
    "nexusbt_tds.import_csv",  # T1.22, #257
    "nexusbt_tds.build_manifest",  # T1.23, #258
    "nexusbt.config.load_config",
    "nexusbt.api.config",
    "nexusbt.pipeline.graph_hash",  # T1.5 (#237)
    "nexusbt.pipeline.factor",  # T1.5 (#237): the node and its hash; running it is T1.12's
    "nexusbt.pipeline.filter",  # #620: a Filter from a window function
    "nexusbt.pipeline.classifier",  # #620: a Classifier from a window function, int codes
    "nexusbt.data.open_snapshot",  # T1.1a (#232), with `nx.open` and these Snapshot members
    "nexusbt.api.open",
    *(f"nexusbt.data.Snapshot.{m}" for m in ("id", "semantic_hash", "value_hash")),
    "nexusbt.data.Snapshot.physical_hash",
    "nexusbt.data.Snapshot.markets",
    *(f"nexusbt.data.Snapshot.{m}" for m in ("profiles", "capabilities", "fallbacks")),  # #233
    "nexusbt.data.Snapshot.calendar",  # T1.3 (#235)
    "nexusbt.data.Snapshot.market_block",  # T1.4 (#236)
    "nexusbt.data.Snapshot.actions",  # T1.8 (#241)
    "nexusbt.data.Snapshot.block_columns",  # T1.13 (#249): a run sizes its chunks
    "nexusbt.api.run_pipeline",  # T1.13 (#249)
    "nexusbt.api.screen",  # T1.13 (#249): `screen(factor, top=n)`
    "nexusbt.api.rerun",  # T1.15 (#250)
    "nexusbt.portfolio.build_targets",  # T3.1a (#908): `top(n)` at equal weights
    "nexusbt.accounting.value",  # T3.3 (#910)
    "nexusbt.accounting.bridge",  # T3.3 (#910): a day without events
    "nexusbt.execution.step_session",  # T3.4 (#911): the skeleton of the seven phases
    "nexusbt.execution.simulate",  # T3.12 (#918): one sleeve, session by session
    "nexusbt.api.backtest",  # T3.13c (#919): one market, long only
}

#: 6.6, the classes whose kind is block or fail: the sub-errors of `NexusBTError`. The warnings
#: and notices are checked with every E1~E39 code in `contracts/test_errors.py`.
ERRORS = (
    "LookAheadError LabelLeakError UnitError ColumnNameError WindowError"
    " UnsupportedCorporateActionError AccountingDataError SnapshotError ReplayError ConfigError"
    " TermDomainError CapabilityError DataAvailabilityError FxStaleError CostTableError"
    " FitLeakError UntrustedRunError BookConflictError BlockOutputError EngineBugError"
    " PretrainedLeakError"
)

NAMES = [(module, name) for module, names in PUBLIC.items() for name in names.split()]
#: Members a document names on a public class: 3.3's `function` of a user Factor (#582).
MEMBERS = [("nexusbt.pipeline", "Factor", "function")]


@pytest.mark.parametrize(("module", "name"), NAMES)
def test_public_name_importable(module: str, name: str) -> None:
    assert hasattr(importlib.import_module(module), name), f"{module} has no {name}"


@pytest.mark.parametrize(("module", "cls", "name"), MEMBERS)
def test_public_member_present(module: str, cls: str, name: str) -> None:
    owner = getattr(importlib.import_module(module), cls)
    assert hasattr(owner, name), f"{module}.{cls} has no {name}"


def stub_functions() -> list[tuple[str, Callable[..., object]]]:
    found: list[tuple[str, Callable[..., object]]] = []
    for module, name in NAMES:
        obj = getattr(importlib.import_module(module), name, None)
        if inspect.isfunction(obj) and f"{module}.{name}" not in BUILT:
            found.append((f"{module}.{name}", obj))
    for path in STUB_CLASSES:
        module, _, cls = path.rpartition(".")
        for name, member in vars(getattr(importlib.import_module(module), cls)).items():
            if not name.startswith("_") and f"{path}.{name}" not in BUILT:  # through a getter
                found.append((f"{path}.{name}", getattr(member, "fget", member)))
    return found


@pytest.mark.parametrize(("label", "function"), stub_functions())
def test_stub_raises_not_implemented(label: str, function: Callable[..., object]) -> None:
    params = inspect.signature(function).parameters.values()
    args = [None for p in params if p.kind in {p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD}]
    kwargs = {p.name: None for p in params if p.kind == p.KEYWORD_ONLY}
    with pytest.raises(NotImplementedError):
        function(*args, **kwargs)


@pytest.mark.parametrize("name", ERRORS.split())
def test_errors_are_nexusbt_errors(name: str) -> None:
    contracts = importlib.import_module("nexusbt.contracts")
    assert issubclass(getattr(contracts, name), contracts.NexusBTError)


def test_column_name_error_is_an_attribute_error() -> None:
    from nexusbt.contracts import ColumnNameError  # 6.6, E7: "subclass of `AttributeError`"

    assert issubclass(ColumnNameError, AttributeError)


@pytest.mark.parametrize("name", ["BookStore"])  # `Index` has its ticket (#248)
def test_store_constructor_raises_not_implemented(name: str, tmp_path: Path) -> None:
    with pytest.raises(NotImplementedError):  # 2.4 `RunStore(root)`, `Index(root)`, ...
        getattr(importlib.import_module("nexusbt.artifacts"), name)(tmp_path)
