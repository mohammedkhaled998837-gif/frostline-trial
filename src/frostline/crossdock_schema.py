"""Schema for cross-dock lanes, flows, and flow allocations.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`CROSSDOCK_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.crossdock_schema import CROSSDOCK_DDL

    MIGRATION_N = CROSSDOCK_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_crossdock_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_crossdock_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``locations``,
``receipts``, ``receipt_lines``, ``orders``, ``products``, ``lots``,
and ``allocations``.

Model notes:

- A lane is a staging lane: an existing ``dock``-kind location
  registered for cross-dock work with a dwell SLA in minutes. The
  location row stays the single source for capacity and status of
  the physical slot; the lane row adds the SLA and its own lifecycle
  (a lane can be taken out of cross-dock service without blocking
  the dock location for ordinary receiving).
- A flow is one receipt line flagged to bypass storage: units are
  staged into the lane as a normal lot at the lane location, so the
  stock and movement ledgers stay the honest record of where units
  physically are. FEFO confirmation deliberately never allocates
  from ``dock`` locations, so cross-dock allocation is explicit: it
  creates ordinary ``allocations`` rows against the staging stock,
  and picking/dispatch then follows the ordinary order path.
- ``crossdock_flow_allocations`` links a flow to the allocation rows
  it created. Picking may split an allocation, so dispatched units
  are counted on the flow at dispatch time rather than re-derived
  from allocation rows afterwards.
- Quantities on the flow are cumulative counters guarded by the
  service inside the write transaction; the CHECK constraints here
  are the backstop, not the policy.

Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet".
"""

from __future__ import annotations

from frostline.schema_common import RETIRED_REGISTER_TAIL_DDL, schema_functions

CROSSDOCK_DDL = (
    """
CREATE TABLE crossdock_lanes (
    id INTEGER PRIMARY KEY,
    location_id INTEGER NOT NULL UNIQUE REFERENCES locations(id),
    dwell_sla_minutes INTEGER NOT NULL DEFAULT 240
        CHECK (dwell_sla_minutes BETWEEN 1 AND 10080),
"""
    + RETIRED_REGISTER_TAIL_DDL
    + """
CREATE TABLE crossdock_flows (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    receipt_line_id INTEGER NOT NULL REFERENCES receipt_lines(id),
    lane_id INTEGER NOT NULL REFERENCES crossdock_lanes(id),
    order_id INTEGER REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    lot_id INTEGER REFERENCES lots(id),
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'staged', 'exception',
                          'dispatched', 'diverted', 'cancelled')),
    expected_qty INTEGER NOT NULL CHECK (expected_qty > 0),
    staged_qty INTEGER NOT NULL DEFAULT 0 CHECK (staged_qty >= 0),
    damaged_qty INTEGER NOT NULL DEFAULT 0 CHECK (damaged_qty >= 0),
    allocated_qty INTEGER NOT NULL DEFAULT 0 CHECK (allocated_qty >= 0),
    dispatched_qty INTEGER NOT NULL DEFAULT 0 CHECK (dispatched_qty >= 0),
    diverted_qty INTEGER NOT NULL DEFAULT 0 CHECK (diverted_qty >= 0),
    exception_kind TEXT NOT NULL DEFAULT ''
        CHECK (exception_kind IN ('', 'short', 'damaged', 'other')),
    exception_note TEXT NOT NULL DEFAULT '',
    planned_at TEXT NOT NULL,
    staged_at TEXT NOT NULL DEFAULT '',
    dispatched_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (dispatched_qty <= allocated_qty),
    CHECK (allocated_qty <= staged_qty),
    CHECK (diverted_qty <= staged_qty - allocated_qty),
    CHECK (status <> 'dispatched' OR dispatched_at <> ''),
    CHECK (status NOT IN ('dispatched', 'diverted', 'cancelled')
           OR closed_at <> '')
);
CREATE UNIQUE INDEX idx_crossdock_flows_one_open_per_line
    ON crossdock_flows(receipt_line_id)
    WHERE status IN ('planned', 'staged', 'exception');
CREATE INDEX idx_crossdock_flows_lane_status
    ON crossdock_flows(lane_id, status);
CREATE INDEX idx_crossdock_flows_order ON crossdock_flows(order_id);
CREATE INDEX idx_crossdock_flows_status_staged
    ON crossdock_flows(status, staged_at);

CREATE TABLE crossdock_flow_allocations (
    id INTEGER PRIMARY KEY,
    flow_id INTEGER NOT NULL REFERENCES crossdock_flows(id),
    allocation_id INTEGER NOT NULL REFERENCES allocations(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    qty_units INTEGER NOT NULL CHECK (qty_units > 0),
    created_at TEXT NOT NULL,
    UNIQUE (flow_id, allocation_id)
);
CREATE INDEX idx_crossdock_flow_allocations_flow
    ON crossdock_flow_allocations(flow_id);
"""
)

CROSSDOCK_TABLES: tuple[str, ...] = (
    "crossdock_lanes",
    "crossdock_flows",
    "crossdock_flow_allocations",
)


apply_crossdock_schema, crossdock_present, require_crossdock_schema = schema_functions(
    name="crossdock",
    label="cross-dock",
    table_label="cross-dock",
    tables=CROSSDOCK_TABLES,
    ddl=CROSSDOCK_DDL,
    missing=(
        "cross-dock tables are missing from this database; "
        "upgrade Frostline so the cross-dock migration runs"
    ),
    plural=True,
)
