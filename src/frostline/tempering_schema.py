"""Schema for the tempering unit (blast-freeze and tempering jobs).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TEMPERING_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION``::

    from frostline.tempering_schema import TEMPERING_DDL

    MIGRATION_N = TEMPERING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_tempering_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_tempering_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. Jobs point at an existing
chamber and customer, job lines point at existing lots, and the
per-chamber concurrent-job limit lives in its own reference table
keyed by chamber so the chambers table itself is never altered.
Nothing existing is changed, so the script is safe on any schema
that already has chambers, customers, and lots.

Temperatures are exact integer milli-degrees Celsius and the charge
rate is exact integer cents per unit-hour, the same milli-unit and
integer-cents discipline the rest of Frostline uses, so job
arithmetic never touches a float.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

TEMPERING_DDL = """
CREATE TABLE tempering_chamber_limits (
    chamber_id INTEGER PRIMARY KEY REFERENCES chambers(id),
    max_concurrent_jobs INTEGER NOT NULL CHECK (max_concurrent_jobs > 0),
    updated_by TEXT NOT NULL DEFAULT 'operator',
    updated_at TEXT NOT NULL
);

CREATE TABLE tempering_jobs (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('blast_freeze', 'temper')),
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'running', 'completed', 'failed', 'cancelled')),
    target_core_milli INTEGER NOT NULL,
    tolerance_milli INTEGER NOT NULL DEFAULT 0 CHECK (tolerance_milli >= 0),
    planned_minutes INTEGER NOT NULL CHECK (planned_minutes > 0),
    rate_cents_per_unit_hour INTEGER NOT NULL DEFAULT 0
        CHECK (rate_cents_per_unit_hour >= 0),
    scheduled_start_at TEXT NOT NULL,
    scheduled_end_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    achieved_core_milli INTEGER,
    charge_cents INTEGER CHECK (charge_cents IS NULL OR charge_cents >= 0),
    failure_reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    CHECK (scheduled_end_at > scheduled_start_at),
    CHECK (status NOT IN ('running', 'completed', 'failed') OR started_at <> ''),
    CHECK (status NOT IN ('completed', 'failed') OR finished_at <> ''),
    CHECK (status <> 'completed' OR achieved_core_milli IS NOT NULL),
    CHECK (status <> 'failed' OR failure_reason <> '')
);
CREATE INDEX idx_tempering_jobs_chamber_status
    ON tempering_jobs(chamber_id, status);
CREATE INDEX idx_tempering_jobs_customer_status
    ON tempering_jobs(customer_id, status);
CREATE INDEX idx_tempering_jobs_status_end
    ON tempering_jobs(status, scheduled_end_at);

CREATE TABLE tempering_job_lines (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES tempering_jobs(id),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    units INTEGER NOT NULL CHECK (units > 0),
    quality_hold INTEGER NOT NULL DEFAULT 0 CHECK (quality_hold IN (0, 1)),
    lot_quarantined INTEGER NOT NULL DEFAULT 0 CHECK (lot_quarantined IN (0, 1)),
    UNIQUE (job_id, lot_id)
);
CREATE INDEX idx_tempering_lines_lot
    ON tempering_job_lines(lot_id);
"""

TEMPERING_TABLES: tuple[str, ...] = (
    "tempering_chamber_limits",
    "tempering_jobs",
    "tempering_job_lines",
)


apply_tempering_schema, tempering_present, require_tempering_schema = schema_functions(
    name="tempering",
    label="tempering",
    table_label="tempering",
    tables=TEMPERING_TABLES,
    ddl=TEMPERING_DDL,
    missing=(
        "tempering tables are missing from this database; "
        "upgrade Frostline so the tempering migration runs"
    ),
    plural=True,
)
