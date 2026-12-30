"""Schema for chamber defrost schedules.

Wired into the numbered migrations as migration 61, after dock
door blackouts. :func:`apply_defrost_schema`
also creates the table directly (that is how the tests build their
databases), and service entry points call
:func:`require_defrost_schema` so an older database fails with a
typed error instead of a raw sqlite message.

One new table is created; nothing existing is altered. A schedule
records one weekly defrost run for one chamber: the weekday it
starts on, the UTC wall-clock start, and how long the coils stay
hot. The chamber is keyed by its code text with no foreign key,
the same shape site opening hours and blackouts use, so a schedule
can be recorded before the chamber register exists; when the
register is present the service checks the chamber is real.

A run may spill past midnight (a 23:40 start with a 45-minute
duration ends on the next weekday), and a Sunday run may spill
into Monday, so overlap is judged on the whole weekly cycle.
Disabled schedules keep their slot on paper but never run and
never block an enabled one. Timestamps are stored as UTC ISO
strings; the start is stored as a canonical ``HH:MM`` clock.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

DEFROST_DDL = """
CREATE TABLE chamber_defrost_schedules (
    id INTEGER PRIMARY KEY,
    chamber_code TEXT NOT NULL,
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    starts_at TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL
        CHECK (duration_minutes BETWEEN 1 AND 720),
    note TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (chamber_code <> '')
);
CREATE UNIQUE INDEX idx_chamber_defrost_identity
    ON chamber_defrost_schedules(chamber_code, weekday, starts_at);
CREATE INDEX idx_chamber_defrost_chamber
    ON chamber_defrost_schedules(chamber_code, enabled, weekday, starts_at);
"""

DEFROST_TABLES: tuple[str, ...] = ("chamber_defrost_schedules",)


apply_defrost_schema, defrost_present, require_defrost_schema = schema_functions(
    name="defrost",
    label="chamber defrost schedules",
    table_label="defrost schedule",
    tables=DEFROST_TABLES,
    ddl=DEFROST_DDL,
    missing=(
        "chamber defrost schedule table is missing from this database; "
        "upgrade Frostline so the defrost migration runs"
    ),
)
