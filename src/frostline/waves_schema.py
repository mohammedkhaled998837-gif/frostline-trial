"""Schema for picking waves (grouped order picking).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`WAVES_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.waves_schema import WAVES_DDL

    MIGRATION_N = WAVES_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_waves_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_waves_schema` so an older database
fails with a typed error instead of a raw sqlite message.

A wave groups orders so one picker walks the warehouse once for
several orders instead of once per order. The wave itself owns no
stock: reservation and picking stay with the order allocation model,
and the wave tables only record membership and release outcome. The
partial unique index on ``wave_orders(order_id)`` is the database
level guarantee that an order sits in at most one open wave; removed
and done memberships stay as history without blocking a later wave.

Timestamps are UTC ISO strings. The optional zone/chamber filter is
planning data recorded on the wave (which part of the building the
wave was planned for); allocation itself remains FEFO across the
warehouse, exactly as a plain order confirmation behaves.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

WAVES_DDL = """
CREATE TABLE picking_waves (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'released', 'picking',
                          'completed', 'cancelled')),
    zone TEXT NOT NULL DEFAULT '',
    chamber_code TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    labour_task_number TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    released_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_picking_waves_status_created
    ON picking_waves(status, created_at, id);

CREATE TABLE wave_orders (
    id INTEGER PRIMARY KEY,
    wave_id INTEGER NOT NULL REFERENCES picking_waves(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'reserved', 'failed',
                          'picking', 'done', 'removed')),
    failure_reason TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    reserved_at TEXT NOT NULL DEFAULT '',
    removed_at TEXT NOT NULL DEFAULT '',
    remove_reason TEXT NOT NULL DEFAULT '',
    UNIQUE (wave_id, order_id)
);
CREATE UNIQUE INDEX idx_wave_orders_one_open_wave
    ON wave_orders(order_id)
    WHERE status IN ('pending', 'reserved', 'failed', 'picking');
CREATE INDEX idx_wave_orders_wave_status
    ON wave_orders(wave_id, status, id);
"""

WAVES_TABLES: tuple[str, ...] = ("picking_waves", "wave_orders")


apply_waves_schema, waves_present, require_waves_schema = schema_functions(
    name="waves",
    label="waves",
    table_label="wave",
    tables=WAVES_TABLES,
    ddl=WAVES_DDL,
    missing=(
        "picking wave tables are missing from this database; "
        "upgrade Frostline so the waves migration runs"
    ),
    plural=True,
)
