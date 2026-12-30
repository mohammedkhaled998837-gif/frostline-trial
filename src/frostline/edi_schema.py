"""Schema for staged EDI 940 interchanges and 945 acknowledgements.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`EDI_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.edi_schema import EDI_DDL

    MIGRATION_N = EDI_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_edi_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_edi_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Five new tables. ``edi_interchanges`` is one received 940 file,
identified for duplicate purposes by ``(sender_id, control_number)``
-- the ISA13 interchange control number is only unique per sender,
so the pair is the guard, backed by a unique index.
``edi_staged_orders`` and ``edi_staged_lines`` hold what the file
asked for, exactly as parsed, before (and after) it becomes draft
orders; a staged order keeps its own status so one bad order never
blocks the rest of the file. ``edi_segment_errors`` is the
per-segment error report: every rejected or suspect segment is kept
with its position, raw text, and reason, attached to the staged
order it belongs to when there is one. ``edi_acknowledgements``
records each generated 945 shipping advice so its outbound control
number is never reused. Nothing existing is altered, so the script
is safe on any database that already has ``orders``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

EDI_DDL = """
CREATE TABLE edi_interchanges (
    id INTEGER PRIMARY KEY,
    sender_id TEXT NOT NULL,
    receiver_id TEXT NOT NULL DEFAULT '',
    control_number TEXT NOT NULL,
    interchange_at TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'staged'
        CHECK (status IN ('staged', 'partial', 'applied', 'rejected')),
    transaction_count INTEGER NOT NULL DEFAULT 0
        CHECK (transaction_count >= 0),
    segment_count INTEGER NOT NULL DEFAULT 0 CHECK (segment_count >= 0),
    error_count INTEGER NOT NULL DEFAULT 0 CHECK (error_count >= 0),
    received_at TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT '',
    UNIQUE (sender_id, control_number)
);
CREATE INDEX idx_edi_interchanges_status
    ON edi_interchanges(status, received_at);

CREATE TABLE edi_staged_orders (
    id INTEGER PRIMARY KEY,
    interchange_id INTEGER NOT NULL REFERENCES edi_interchanges(id),
    transaction_control TEXT NOT NULL DEFAULT '',
    order_reference TEXT NOT NULL DEFAULT '',
    customer_code TEXT NOT NULL DEFAULT '',
    requested_ship_at TEXT NOT NULL DEFAULT '',
    carrier TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'staged'
        CHECK (status IN ('staged', 'error', 'applied')),
    error_count INTEGER NOT NULL DEFAULT 0 CHECK (error_count >= 0),
    created_order_reference TEXT NOT NULL DEFAULT '',
    staged_at TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'applied' OR created_order_reference <> '')
);
CREATE INDEX idx_edi_staged_orders_interchange
    ON edi_staged_orders(interchange_id, status);
CREATE INDEX idx_edi_staged_orders_reference
    ON edi_staged_orders(order_reference);

CREATE TABLE edi_staged_lines (
    id INTEGER PRIMARY KEY,
    staged_order_id INTEGER NOT NULL REFERENCES edi_staged_orders(id),
    line_number INTEGER NOT NULL CHECK (line_number >= 0),
    sku TEXT NOT NULL DEFAULT '',
    qty_units INTEGER NOT NULL DEFAULT 0 CHECK (qty_units >= 0),
    uom TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_edi_staged_lines_order
    ON edi_staged_lines(staged_order_id, line_number);

CREATE TABLE edi_segment_errors (
    id INTEGER PRIMARY KEY,
    interchange_id INTEGER NOT NULL REFERENCES edi_interchanges(id),
    staged_order_id INTEGER REFERENCES edi_staged_orders(id),
    segment_index INTEGER NOT NULL CHECK (segment_index >= 0),
    segment_tag TEXT NOT NULL DEFAULT '',
    segment_text TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_edi_segment_errors_interchange
    ON edi_segment_errors(interchange_id, segment_index);

CREATE TABLE edi_acknowledgements (
    id INTEGER PRIMARY KEY,
    order_reference TEXT NOT NULL,
    interchange_id INTEGER REFERENCES edi_interchanges(id),
    receiver_id TEXT NOT NULL DEFAULT '',
    control_number TEXT NOT NULL UNIQUE,
    segment_count INTEGER NOT NULL DEFAULT 0 CHECK (segment_count >= 0),
    generated_at TEXT NOT NULL
);
CREATE INDEX idx_edi_acknowledgements_order
    ON edi_acknowledgements(order_reference, generated_at);
"""

EDI_TABLES: tuple[str, ...] = (
    "edi_interchanges",
    "edi_staged_orders",
    "edi_staged_lines",
    "edi_segment_errors",
    "edi_acknowledgements",
)


apply_edi_schema, edi_present, require_edi_schema = schema_functions(
    name="edi",
    label="EDI",
    table_label="EDI",
    tables=EDI_TABLES,
    ddl=EDI_DDL,
    missing=(
        "EDI tables are missing from this database; upgrade Frostline so the EDI migration runs"
    ),
    plural=True,
)
