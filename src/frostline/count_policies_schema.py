"""Schema for cycle-count policies and the count schedule.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`COUNT_POLICIES_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.count_policies_schema import COUNT_POLICIES_DDL

    MIGRATION_N = COUNT_POLICIES_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_count_policies_schema` creates the
tables directly (that is how the tests build their databases), and
service entry points call :func:`require_count_policies_schema` so an
older database fails with a typed error instead of a raw sqlite
message.

Two new tables. A policy carries the ABC velocity thresholds (gross
movement units inside a trailing window), how often each class must
be counted, the variance tolerance in basis points, and the planned
minutes a count task is raised with. Exactly one policy may be
active at a time; the service enforces that inside its transaction.

A schedule item is one location falling due under one policy: the
class and velocity it was judged by, when it was last counted, and
the date it fell (or falls) due. ``labour_task_id`` is a plain
integer rather than a foreign key on purpose: the schedule must keep
working on a database that predates the labour tables, and a task
link is bookkeeping, not stock truth. ``count_id`` does reference
``counts`` because a completed item names the count that satisfied
it, and counts have existed since the first migration. Nothing
existing is altered, so the script is safe on any database that
already has ``locations`` and ``counts``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

COUNT_POLICIES_DDL = """
CREATE TABLE count_policies (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'retired')),
    window_days INTEGER NOT NULL CHECK (window_days > 0),
    a_min_velocity_units INTEGER NOT NULL
        CHECK (a_min_velocity_units > 0),
    b_min_velocity_units INTEGER NOT NULL
        CHECK (b_min_velocity_units >= 0),
    a_frequency_days INTEGER NOT NULL CHECK (a_frequency_days > 0),
    b_frequency_days INTEGER NOT NULL CHECK (b_frequency_days > 0),
    c_frequency_days INTEGER NOT NULL CHECK (c_frequency_days > 0),
    tolerance_bps INTEGER NOT NULL DEFAULT 0
        CHECK (tolerance_bps BETWEEN 0 AND 10000),
    count_minutes INTEGER NOT NULL DEFAULT 30
        CHECK (count_minutes > 0),
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    activated_at TEXT NOT NULL DEFAULT '',
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (a_min_velocity_units > b_min_velocity_units),
    CHECK (a_frequency_days <= b_frequency_days
           AND b_frequency_days <= c_frequency_days),
    CHECK (status <> 'active' OR activated_at <> ''),
    CHECK (status <> 'retired' OR retired_at <> '')
);
CREATE INDEX idx_count_policies_status
    ON count_policies(status, code);

CREATE TABLE count_schedule_items (
    id INTEGER PRIMARY KEY,
    policy_id INTEGER NOT NULL REFERENCES count_policies(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    abc_class TEXT NOT NULL CHECK (abc_class IN ('A', 'B', 'C')),
    velocity_units INTEGER NOT NULL CHECK (velocity_units >= 0),
    last_counted_at TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'task_created',
                          'completed', 'cancelled')),
    labour_task_id INTEGER,
    count_id INTEGER REFERENCES counts(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'task_created' OR labour_task_id IS NOT NULL),
    CHECK (status <> 'completed'
           OR (completed_at <> '' AND count_id IS NOT NULL))
);
CREATE UNIQUE INDEX idx_count_schedule_open_item
    ON count_schedule_items(policy_id, location_id)
    WHERE status IN ('scheduled', 'task_created');
CREATE INDEX idx_count_schedule_policy_status
    ON count_schedule_items(policy_id, status, due_date);
CREATE INDEX idx_count_schedule_location
    ON count_schedule_items(location_id, status);
"""

COUNT_POLICIES_TABLES: tuple[str, ...] = ("count_policies", "count_schedule_items")


apply_count_policies_schema, count_policies_present, require_count_policies_schema = (
    schema_functions(
        name="count_policies",
        label="count policies",
        table_label="count-policy",
        tables=COUNT_POLICIES_TABLES,
        ddl=COUNT_POLICIES_DDL,
        missing=(
            "count policy tables are missing from this database; "
            "upgrade Frostline so the count policies migration runs"
        ),
        plural=True,
    )
)
