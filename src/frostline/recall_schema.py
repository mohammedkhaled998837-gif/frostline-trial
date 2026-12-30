"""Schema for lot recall management.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`RECALL_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.recall_schema import RECALL_DDL

    MIGRATION_N = RECALL_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_recall_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_recall_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Four new tables point at the existing ``products``, ``lots``, and
``customers`` tables; nothing existing is altered, so the script is
safe on any schema v1+ database. A recall snapshots its affected lots
and customer exposures at open time: the snapshot is the evidence of
what was known when the recall was raised, so later stock movements
never rewrite it. Recovery counters on each exposure are guarded by
CHECKs so the database itself refuses to account for more units than
were shipped; every recovery also lands in an append-only ledger.
Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

RECALL_DDL = """
CREATE TABLE recalls (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'contained', 'closed', 'cancelled')),
    severity TEXT NOT NULL DEFAULT 'high'
        CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    reason TEXT NOT NULL,
    scope_lot_codes TEXT NOT NULL DEFAULT '',
    scope_expiry_from TEXT NOT NULL DEFAULT '',
    scope_expiry_to TEXT NOT NULL DEFAULT '',
    scope_received_from TEXT NOT NULL DEFAULT '',
    scope_received_to TEXT NOT NULL DEFAULT '',
    write_off_reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    opened_at TEXT NOT NULL,
    contained_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (scope_expiry_from = '' OR scope_expiry_to = ''
           OR scope_expiry_from <= scope_expiry_to),
    CHECK (scope_received_from = '' OR scope_received_to = ''
           OR scope_received_from <= scope_received_to),
    CHECK (status NOT IN ('contained', 'closed') OR contained_at <> ''),
    CHECK (status <> 'closed' OR closed_at <> ''),
    CHECK (status <> 'cancelled' OR cancelled_at <> '')
);
CREATE INDEX idx_recalls_product ON recalls(product_id, status);
CREATE INDEX idx_recalls_status ON recalls(status, opened_at);

CREATE TABLE recall_lots (
    id INTEGER PRIMARY KEY,
    recall_id INTEGER NOT NULL REFERENCES recalls(id),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    lot_code TEXT NOT NULL,
    lot_status_at_open TEXT NOT NULL,
    on_hand_units_at_open INTEGER NOT NULL CHECK (on_hand_units_at_open >= 0),
    shipped_units_at_open INTEGER NOT NULL CHECK (shipped_units_at_open >= 0),
    containment TEXT NOT NULL DEFAULT 'pending'
        CHECK (containment IN ('pending', 'quarantined',
                               'already_quarantined', 'blocked')),
    containment_note TEXT NOT NULL DEFAULT '',
    contained_at TEXT NOT NULL DEFAULT '',
    UNIQUE (recall_id, lot_id),
    CHECK (containment = 'pending' OR contained_at <> '')
);
CREATE INDEX idx_recall_lots_recall ON recall_lots(recall_id);
CREATE INDEX idx_recall_lots_lot ON recall_lots(lot_id);

CREATE TABLE recall_exposures (
    id INTEGER PRIMARY KEY,
    recall_id INTEGER NOT NULL REFERENCES recalls(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_reference TEXT NOT NULL,
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    shipped_units INTEGER NOT NULL CHECK (shipped_units > 0),
    returned_units INTEGER NOT NULL DEFAULT 0 CHECK (returned_units >= 0),
    destroyed_units INTEGER NOT NULL DEFAULT 0 CHECK (destroyed_units >= 0),
    written_off_units INTEGER NOT NULL DEFAULT 0
        CHECK (written_off_units >= 0),
    notified_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE (recall_id, customer_id, order_reference, lot_id),
    CHECK (returned_units + destroyed_units + written_off_units
           <= shipped_units)
);
CREATE INDEX idx_recall_exposures_recall ON recall_exposures(recall_id);
CREATE INDEX idx_recall_exposures_customer
    ON recall_exposures(customer_id, recall_id);

CREATE TABLE recall_recoveries (
    id INTEGER PRIMARY KEY,
    recall_id INTEGER NOT NULL REFERENCES recalls(id),
    exposure_id INTEGER NOT NULL REFERENCES recall_exposures(id),
    kind TEXT NOT NULL CHECK (kind IN ('returned', 'destroyed', 'written_off')),
    qty_units INTEGER NOT NULL CHECK (qty_units > 0),
    reference TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL DEFAULT 'operator',
    recorded_at TEXT NOT NULL
);
CREATE INDEX idx_recall_recoveries_recall ON recall_recoveries(recall_id);
CREATE INDEX idx_recall_recoveries_exposure ON recall_recoveries(exposure_id);
"""

RECALL_TABLES: tuple[str, ...] = (
    "recalls",
    "recall_lots",
    "recall_exposures",
    "recall_recoveries",
)


apply_recall_schema, recall_present, require_recall_schema = schema_functions(
    name="recall",
    label="recall",
    table_label="recall",
    tables=RECALL_TABLES,
    ddl=RECALL_DDL,
    missing=(
        "recall tables are missing from this database; "
        "upgrade Frostline so the recall migration runs"
    ),
    plural=True,
)
