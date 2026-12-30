"""Schema for the maintenance unit (equipment, plans, work orders).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`MAINTENANCE_DDL` as migration 5 in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to 5::

    from frostline.maintenance_schema import MAINTENANCE_DDL

    MIGRATION_5 = MAINTENANCE_DDL
    MIGRATIONS = (..., (5, MIGRATION_5))   # and SCHEMA_VERSION = 5

Until that lands, :func:`apply_maintenance_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_maintenance_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. Equipment optionally points
at an existing chamber and/or site, calibrations point at existing
sensors, and downtime points at chambers/equipment; nothing existing
is altered, so the script is safe on any schema v4 database (sites
must exist for the ``site_id`` foreign key target).
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

MAINTENANCE_DDL = """
CREATE TABLE maintenance_equipment (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('compressor', 'evaporator', 'door', 'forklift',
                        'generator', 'sensor', 'other')),
    chamber_id INTEGER REFERENCES chambers(id),
    site_id INTEGER REFERENCES sites(id),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'maintenance', 'out_of_service', 'retired')),
    manufacturer TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    serial_number TEXT NOT NULL DEFAULT '',
    installed_on TEXT NOT NULL DEFAULT '',
    warranty_until TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (installed_on = '' OR warranty_until = ''
           OR warranty_until >= installed_on)
);
CREATE INDEX idx_maintenance_equipment_chamber
    ON maintenance_equipment(chamber_id, status);
CREATE INDEX idx_maintenance_equipment_site
    ON maintenance_equipment(site_id, status);
CREATE INDEX idx_maintenance_equipment_kind
    ON maintenance_equipment(kind, status);

CREATE TABLE maintenance_plans (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    equipment_id INTEGER NOT NULL REFERENCES maintenance_equipment(id),
    title TEXT NOT NULL,
    interval_days INTEGER NOT NULL CHECK (interval_days > 0),
    checklist TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'retired')),
    last_done_on TEXT NOT NULL DEFAULT '',
    next_due_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_maintenance_plans_due
    ON maintenance_plans(status, next_due_on);
CREATE INDEX idx_maintenance_plans_equipment
    ON maintenance_plans(equipment_id, status);

CREATE TABLE maintenance_work_orders (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    equipment_id INTEGER REFERENCES maintenance_equipment(id),
    plan_id INTEGER REFERENCES maintenance_plans(id),
    chamber_id INTEGER REFERENCES chambers(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
    assignee TEXT NOT NULL DEFAULT '',
    scheduled_for TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    completed_by TEXT NOT NULL DEFAULT '',
    cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
    downtime_minutes INTEGER NOT NULL DEFAULT 0 CHECK (downtime_minutes >= 0),
    resolution_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (status <> 'done' OR completed_at <> ''),
    CHECK (plan_id IS NULL OR equipment_id IS NOT NULL)
);
CREATE INDEX idx_maintenance_work_status
    ON maintenance_work_orders(status, priority, scheduled_for);
CREATE INDEX idx_maintenance_work_equipment
    ON maintenance_work_orders(equipment_id, status);
CREATE INDEX idx_maintenance_work_plan
    ON maintenance_work_orders(plan_id, status);

CREATE TABLE maintenance_calibrations (
    id INTEGER PRIMARY KEY,
    sensor_id INTEGER NOT NULL REFERENCES sensors(id),
    calibrated_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    calibrated_by TEXT NOT NULL DEFAULT 'operator',
    certificate_ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (due_at > calibrated_at)
);
CREATE INDEX idx_maintenance_calibrations_sensor
    ON maintenance_calibrations(sensor_id, calibrated_at);

CREATE TABLE maintenance_downtime (
    id INTEGER PRIMARY KEY,
    equipment_id INTEGER REFERENCES maintenance_equipment(id),
    chamber_id INTEGER REFERENCES chambers(id),
    work_order_id INTEGER REFERENCES maintenance_work_orders(id),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    reported_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    CHECK (equipment_id IS NOT NULL OR chamber_id IS NOT NULL),
    CHECK (ended_at = '' OR ended_at >= started_at)
);
CREATE INDEX idx_maintenance_downtime_chamber
    ON maintenance_downtime(chamber_id, started_at);
CREATE INDEX idx_maintenance_downtime_equipment
    ON maintenance_downtime(equipment_id, started_at);
CREATE INDEX idx_maintenance_downtime_open
    ON maintenance_downtime(ended_at, started_at);
"""

MAINTENANCE_TABLES: tuple[str, ...] = (
    "maintenance_equipment",
    "maintenance_plans",
    "maintenance_work_orders",
    "maintenance_calibrations",
    "maintenance_downtime",
)


apply_maintenance_schema, maintenance_present, require_maintenance_schema = schema_functions(
    name="maintenance",
    label="maintenance",
    table_label="maintenance",
    tables=MAINTENANCE_TABLES,
    ddl=MAINTENANCE_DDL,
    missing=(
        "maintenance tables are missing from this database; "
        "upgrade Frostline so the maintenance migration runs"
    ),
    plural=True,
)
