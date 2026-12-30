"""Schema for dock door blackout windows.

Wired into the numbered migrations as migration 60.
:func:`apply_blackout_schema` also creates the table directly
(that is how the tests build their databases), and service entry
points call :func:`require_blackout_schema` so an older database
fails with a typed error instead of a raw sqlite message. Dock
booking alone tolerates the missing table, so a pre-migration
database keeps booking as before.

One new table is created; nothing existing is altered. A blackout
records a UTC window during which one dock door must not be booked
-- seal replacement, leveller repair, a yard closure -- with the
reason kept on the record. The door is keyed by its code text with
no foreign key, the same shape site opening hours and holiday packs
use, so a blackout can be recorded before the door register exists;
when the register is present the service checks the door is real.

Windows are half-open: a blackout ending at 10:00 and another
starting at 10:00 share the door cleanly. Cancelling keeps the row
(and its reason) for history; only active windows block the door.
Timestamps are stored as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

BLACKOUT_DDL = """
CREATE TABLE dock_door_blackouts (
    id INTEGER PRIMARY KEY,
    door_code TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'cancelled')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancelled_by TEXT NOT NULL DEFAULT '',
    CHECK (door_code <> ''),
    CHECK (reason <> ''),
    CHECK (ends_at > starts_at),
    CHECK ((status = 'cancelled') = (cancelled_at <> ''))
);
CREATE UNIQUE INDEX idx_dock_door_blackouts_active_identity
    ON dock_door_blackouts(door_code, starts_at, ends_at)
    WHERE status = 'active';
CREATE INDEX idx_dock_door_blackouts_door_window
    ON dock_door_blackouts(door_code, status, starts_at, ends_at);
"""

BLACKOUT_TABLES: tuple[str, ...] = ("dock_door_blackouts",)


apply_blackout_schema, blackout_present, require_blackout_schema = schema_functions(
    name="blackout",
    label="dock door blackouts",
    table_label="blackout",
    tables=BLACKOUT_TABLES,
    ddl=BLACKOUT_DDL,
    missing=(
        "dock door blackout table is missing from this database; "
        "upgrade Frostline so the blackouts migration runs"
    ),
)
