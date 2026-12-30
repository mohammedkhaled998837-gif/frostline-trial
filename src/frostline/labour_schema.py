"""Schema for the labour unit (workers, shifts, and tasks).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`LABOUR_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.labour_schema import LABOUR_DDL

    MIGRATION_N = LABOUR_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_labour_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_labour_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created, and nothing existing is
referenced, so the script is safe on any Frostline database. Task
references (a receipt, an order, a count) are stored as data — kind
plus code — rather than foreign keys, because work is often raised
against a document from another system before it exists here.

Money is exact integer cents. A shift snapshots the worker's hourly
rate at creation, so a later pay rise never rewrites the cost of
shifts already worked. Timestamps are UTC ISO strings; durations are
whole minutes.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

LABOUR_DDL = """
CREATE TABLE labour_workers (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0
        CHECK (hourly_rate_cents >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'suspended', 'left')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    status_changed_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE labour_shifts (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    break_minutes INTEGER NOT NULL DEFAULT 0 CHECK (break_minutes >= 0),
    standard_minutes INTEGER NOT NULL DEFAULT 480
        CHECK (standard_minutes > 0),
    overtime_multiplier_bps INTEGER NOT NULL DEFAULT 15000
        CHECK (overtime_multiplier_bps >= 10000),
    hourly_rate_cents INTEGER NOT NULL CHECK (hourly_rate_cents >= 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (ends_at > starts_at)
);
CREATE INDEX idx_labour_shifts_worker_time
    ON labour_shifts(worker_id, starts_at, ends_at);
CREATE INDEX idx_labour_shifts_starts
    ON labour_shifts(starts_at);

CREATE TABLE labour_tasks (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL
        CHECK (kind IN ('receive', 'pick', 'count', 'inspect',
                        'temper', 'other')),
    title TEXT NOT NULL,
    reference_kind TEXT NOT NULL DEFAULT ''
        CHECK (reference_kind IN ('', 'receipt', 'order', 'count',
                                  'transfer', 'manual')),
    reference_code TEXT NOT NULL DEFAULT '',
    planned_minutes INTEGER NOT NULL CHECK (planned_minutes > 0),
    priority TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'assigned', 'in_progress',
                          'done', 'cancelled')),
    worker_id INTEGER REFERENCES labour_workers(id),
    shift_id INTEGER REFERENCES labour_shifts(id),
    window_start TEXT NOT NULL DEFAULT '',
    window_end TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    actual_minutes INTEGER CHECK (actual_minutes IS NULL
                                  OR actual_minutes > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK ((reference_kind = '') = (reference_code = '')),
    CHECK ((window_start = '') = (window_end = '')),
    CHECK (window_end = '' OR window_end > window_start),
    CHECK (status <> 'done' OR (completed_at <> ''
                                 AND actual_minutes IS NOT NULL)),
    CHECK (status NOT IN ('assigned', 'in_progress', 'done')
           OR worker_id IS NOT NULL)
);
CREATE INDEX idx_labour_tasks_status_created
    ON labour_tasks(status, created_at, id);
CREATE INDEX idx_labour_tasks_worker_status
    ON labour_tasks(worker_id, status);
CREATE INDEX idx_labour_tasks_completed
    ON labour_tasks(completed_at);
"""

LABOUR_TABLES: tuple[str, ...] = (
    "labour_workers",
    "labour_shifts",
    "labour_tasks",
)


apply_labour_schema, labour_present, require_labour_schema = schema_functions(
    name="labour",
    label="labour",
    table_label="labour",
    tables=LABOUR_TABLES,
    ddl=LABOUR_DDL,
    missing=(
        "labour tables are missing from this database; "
        "upgrade Frostline so the labour migration runs"
    ),
    plural=True,
)
