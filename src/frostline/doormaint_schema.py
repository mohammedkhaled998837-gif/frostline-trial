"""Schema for planned dock door maintenance windows.

Wired into the numbered migrations as migration 64, following
the chamber-budgets migration. :func:`apply_doormaint_schema`
creates the table directly (that is how the tests build their
databases) and service entry points
call :func:`require_doormaint_schema` so an older database fails
with a typed error instead of a raw sqlite message. Dock booking
alone tolerates the missing table, so a pre-migration database
keeps booking as before.

One new table is created; nothing existing is altered. A
maintenance window records planned work on one dock door -- a
leveller overhaul, a door-curtain refit, a sensor swap -- with
the contractor and work-order reference kept on the record when
known. The door is keyed by its code text with no foreign key,
the same shape blackout windows use, so work can be planned
before the door register exists; when the register is present
the service checks the door is real.

Windows are half-open: maintenance ending at 10:00 and a booking
starting at 10:00 share the door cleanly. Only scheduled windows
block the door; completing the work early (or cancelling it)
keeps the row for history and frees the rest of the window.
Timestamps are stored as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

DOORMAINT_DDL = """
CREATE TABLE dock_door_maintenance_windows (
    id INTEGER PRIMARY KEY,
    door_code TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    work TEXT NOT NULL,
    contractor TEXT NOT NULL DEFAULT '',
    work_order TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'completed', 'cancelled')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    closed_by TEXT NOT NULL DEFAULT '',
    CHECK (door_code <> ''),
    CHECK (work <> ''),
    CHECK (ends_at > starts_at),
    CHECK ((status <> 'scheduled') = (closed_at <> ''))
);
CREATE UNIQUE INDEX idx_dock_door_maintenance_scheduled_identity
    ON dock_door_maintenance_windows(door_code, starts_at, ends_at)
    WHERE status = 'scheduled';
CREATE INDEX idx_dock_door_maintenance_door_window
    ON dock_door_maintenance_windows(door_code, status, starts_at, ends_at);
"""

DOORMAINT_TABLES: tuple[str, ...] = ("dock_door_maintenance_windows",)


apply_doormaint_schema, doormaint_present, require_doormaint_schema = schema_functions(
    name="doormaint",
    label="dock door maintenance windows",
    table_label="maintenance-window",
    tables=DOORMAINT_TABLES,
    ddl=DOORMAINT_DDL,
    missing=(
        "dock door maintenance window table is missing from this database; "
        "upgrade Frostline so the door-maintenance migration runs"
    ),
)
