"""Schema for the quality / HACCP unit (checklists, inspections, NCRs).

This DDL is deliberately *not* wired into ``db.py`` yet: a parallel
refactor is splitting the migrations out of that module and another
unit owns the next migration number. The builder adds
:data:`QUALITY_DDL` as the following numbered migration (after the
multi-site migration) and bumps ``SCHEMA_VERSION``; until then
:func:`apply_quality_schema` creates the tables directly, which is how
the tests build their databases.

Wiring for the builder, in ``db_migrations.py`` (or ``db.py`` if the
split has not landed)::

    from frostline.quality_schema import QUALITY_DDL

    _MIGRATION_N = QUALITY_DDL
    MIGRATIONS = (..., (N, _MIGRATION_N))   # and SCHEMA_VERSION = N

The DDL only creates new tables and indexes; it references existing
``chambers``, ``lots`` and ``excursions`` rows but alters nothing, so
it is safe on any database at schema version 2 or later.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

QUALITY_DDL = """
CREATE TABLE quality_checklists (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    created_at TEXT NOT NULL
);

CREATE TABLE quality_checklist_items (
    id INTEGER PRIMARY KEY,
    checklist_id INTEGER NOT NULL REFERENCES quality_checklists(id),
    position INTEGER NOT NULL CHECK (position > 0),
    prompt TEXT NOT NULL,
    check_type TEXT NOT NULL DEFAULT 'boolean'
        CHECK (check_type IN ('boolean', 'numeric')),
    min_milli INTEGER,
    max_milli INTEGER,
    unit TEXT NOT NULL DEFAULT '',
    severity_on_fail TEXT NOT NULL DEFAULT 'major'
        CHECK (severity_on_fail IN ('minor', 'major', 'critical')),
    required INTEGER NOT NULL DEFAULT 1 CHECK (required IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE (checklist_id, position),
    CHECK (min_milli IS NULL OR max_milli IS NULL OR min_milli <= max_milli),
    CHECK (check_type = 'numeric' OR (min_milli IS NULL AND max_milli IS NULL))
);
CREATE INDEX idx_quality_items_checklist
    ON quality_checklist_items(checklist_id, position);

CREATE TABLE quality_inspections (
    id INTEGER PRIMARY KEY,
    checklist_id INTEGER NOT NULL REFERENCES quality_checklists(id),
    chamber_id INTEGER REFERENCES chambers(id),
    area TEXT NOT NULL DEFAULT '',
    scheduled_for TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'in_progress', 'completed', 'cancelled')),
    assigned_to TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    completed_by TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '' CHECK (result IN ('', 'pass', 'fail')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (chamber_id IS NOT NULL OR area <> ''),
    CHECK (status <> 'completed' OR result IN ('pass', 'fail'))
);
CREATE INDEX idx_quality_inspections_due
    ON quality_inspections(status, scheduled_for);
CREATE INDEX idx_quality_inspections_checklist
    ON quality_inspections(checklist_id, status);
CREATE INDEX idx_quality_inspections_chamber
    ON quality_inspections(chamber_id, status);

CREATE TABLE quality_inspection_results (
    id INTEGER PRIMARY KEY,
    inspection_id INTEGER NOT NULL REFERENCES quality_inspections(id),
    item_id INTEGER NOT NULL REFERENCES quality_checklist_items(id),
    outcome TEXT NOT NULL CHECK (outcome IN ('pass', 'fail', 'na')),
    measured_milli INTEGER,
    observed TEXT NOT NULL DEFAULT '',
    lot_id INTEGER REFERENCES lots(id),
    excursion_id INTEGER REFERENCES excursions(id),
    note TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL DEFAULT 'operator',
    recorded_at TEXT NOT NULL,
    UNIQUE (inspection_id, item_id)
);
CREATE INDEX idx_quality_results_inspection
    ON quality_inspection_results(inspection_id);
CREATE INDEX idx_quality_results_item
    ON quality_inspection_results(item_id, outcome);

CREATE TABLE quality_nonconformances (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('inspection', 'manual', 'excursion')),
    inspection_id INTEGER REFERENCES quality_inspections(id),
    result_id INTEGER REFERENCES quality_inspection_results(id),
    chamber_id INTEGER REFERENCES chambers(id),
    lot_id INTEGER REFERENCES lots(id),
    excursion_id INTEGER REFERENCES excursions(id),
    severity TEXT NOT NULL DEFAULT 'major'
        CHECK (severity IN ('minor', 'major', 'critical')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'contained', 'closed', 'void')),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    raised_by TEXT NOT NULL DEFAULT 'operator',
    raised_at TEXT NOT NULL,
    containment_note TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    closed_by TEXT NOT NULL DEFAULT '',
    closure_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_quality_ncr_status
    ON quality_nonconformances(status, severity);
CREATE INDEX idx_quality_ncr_chamber
    ON quality_nonconformances(chamber_id, status);
CREATE INDEX idx_quality_ncr_lot
    ON quality_nonconformances(lot_id, status);

CREATE TABLE quality_corrective_actions (
    id INTEGER PRIMARY KEY,
    ncr_id INTEGER NOT NULL REFERENCES quality_nonconformances(id),
    title TEXT NOT NULL,
    owner TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'awaiting_verification',
                          'closed', 'cancelled')),
    completed_at TEXT NOT NULL DEFAULT '',
    completed_by TEXT NOT NULL DEFAULT '',
    completion_note TEXT NOT NULL DEFAULT '',
    verified_at TEXT NOT NULL DEFAULT '',
    verified_by TEXT NOT NULL DEFAULT '',
    verification_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (status <> 'closed' OR verified_by <> '')
);
CREATE INDEX idx_quality_actions_ncr
    ON quality_corrective_actions(ncr_id, status);
CREATE INDEX idx_quality_actions_due
    ON quality_corrective_actions(status, due_date);
"""

QUALITY_TABLES: tuple[str, ...] = (
    "quality_checklists",
    "quality_checklist_items",
    "quality_inspections",
    "quality_inspection_results",
    "quality_nonconformances",
    "quality_corrective_actions",
)


apply_quality_schema, quality_present, require_quality_schema = schema_functions(
    name="quality",
    label="quality",
    table_label="quality",
    tables=QUALITY_TABLES,
    ddl=QUALITY_DDL,
    missing=(
        "quality tables are missing from this database; "
        "upgrade Frostline so the quality migration runs"
    ),
    plural=True,
)
