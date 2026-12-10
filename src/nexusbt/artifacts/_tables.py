"""The canonical tables of a saved run, their columns in the order of spec 5.9.1."""

from __future__ import annotations

import pyarrow as pa

from nexusbt.contracts import ID_COLUMN

_S, _I, _F = pa.string(), pa.int64(), pa.float64()

#: `decisions.parquet` (5.9.1): `DecisionContext`'s fields (5.1.3), one row a decision.
DECISIONS = pa.schema([
    ("decision_id", _S), ("snapshot_id", _S), ("snapshot_semantic_hash", _S), ("sleeve_id", _S),
    ("calendar_id", _S), ("session_date", pa.date32()),
    ("decision_ts", pa.timestamp("us", tz="UTC")), ("clock", _S), ("availability_policy", _S),
    ("scheduled", pa.bool_()), ("anchor_decision_id", _S),
])  # fmt: skip
DECISIONS_KEY = ("decision_id",)

#: `orders.parquet` (5.9.1 [11.6]): one row an order event, and one a decision's
#: `order_suppressed`, which belongs to no order (#921 Decisions, 7).
ORDERS = pa.schema([
    ("event_id", _S), ("event_kind", _S), ("phase", _S), ("order_id", _S), ("decision_id", _S),
    ("ts_event", pa.timestamp("us", tz="UTC")), ("session_date", pa.date32()), ("sleeve_id", _S),
    (ID_COLUMN, _S), ("purpose", _S), ("order_type", _S), ("side", _S), ("tif", _S),
    ("limit_price", _F), ("stop_price", _F), ("trigger_state", _S), ("requested_qty", _I),
    ("filled_qty", _I), ("cancelled_qty", _I), ("remaining_qty", _I), ("fill_qty", _I),
    ("fill_price", _F), ("currency", _S), ("fill_value_minor", _I), ("commission_minor", _I),
    ("tax_minor", _I), ("spread_cost_minor", _I), ("impact_cost_minor", _I),
    ("other_cost_minor", _I), ("bps_cost_minor", _I), ("cost_unrounded", _F),
    ("status", _S), ("reason", _S), ("snapshot_id", _S), ("model_version", _S),
    ("fill_resolution", _S), ("fill_rule", _S), ("decision_price", _F), ("arrival_price", _F),
    ("price_unrounded", _F), ("capacity_bound_reason", _S), ("new_listing", pa.bool_()),
    ("effective_price", _F),
    ("outside_range", pa.bool_()), ("slip_vs_decision_bps", _F), ("slip_vs_arrival_bps", _F),
])  # fmt: skip
#: The key its value hash sorts the rows by (5.9.4): each event has its own id.
ORDERS_KEY = ("event_id",)

#: `account_events.parquet` (5.9.1), schema `nexusbt-events/1`, named in the file's metadata.
ACCOUNT_EVENTS = pa.schema([
    ("event_id", _S), ("seq", _I), ("ts_event", pa.timestamp("us", tz="UTC")),
    ("session_date", pa.date32()), ("phase", _S), ("sleeve_id", _S), (ID_COLUMN, _S),
    ("kind", _S), ("event_chain_id", _S), ("amount_minor", _I), ("currency", _S),
    ("amount_unrounded", _F), ("qty_delta", _I), ("cash_after_minor", _I),
    ("ts_known", pa.timestamp("us", tz="UTC")), ("shortfall", pa.bool_()), ("snapshot_id", _S),
    ("reason", _S),
], metadata={"schema": "nexusbt-events/1"})  # fmt: skip
ACCOUNT_EVENTS_KEY = ("event_id",)

#: `daily.parquet` (5.9.1): a market's rows, one a session, amounts in its minor units (#921
#: Decisions, 11); the nine lines of the bridge (5.6.9) last.
DAILY = pa.schema([
    ("valuation_date", pa.date32()), ("scope", _S), ("ccy", _S),
    *((name, _I) for name in ("nav_economic", "nav_decision", "decision_value", "cash",
                              "positions_value", "receivables", "unknown_entitlements")),
    ("ret", _F),
    *((f"cost_{name}", _I) for name in ("commission", "tax", "spread", "impact", "other",
                                         "bps")),
    ("sleeve_weight", _F),
    *((f"bridge_{name}", _I) for name in ("price_pnl", "distributions", "action_corrections",
                                           "costs", "financing", "taxes", "external_flows",
                                           "fx", "rounding")),
])  # fmt: skip
DAILY_KEY = ("valuation_date", "scope")
