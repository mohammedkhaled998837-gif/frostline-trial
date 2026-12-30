"""Schema for the location quarantine-zone register.

Wired into the numbered migrations as migration 66, after
customer credit holds (65). :func:`apply_quarantine_schema`
creates the table directly (that is how the tests build their
databases) and service entry points call
:func:`require_quarantine_schema` so an older database fails
with a typed error instead of a raw sqlite message. The
movement-side refusal alone tolerates the missing table, so a
pre-migration database keeps moving stock as before.

One new table is created; nothing existing is altered. A
quarantine hold records that one storage location is fenced off
-- a pest sighting, a temperature excursion, damaged racking, a
quality investigation -- with the reason, the kind of zone, and
an optional review date kept on the record. The location is
keyed by code text with no foreign key, the same shape credit
holds use, so a hold can be recorded before the location
register exists; when the register is present the service
checks the location is real.

At most one hold per location is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the location for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import HOLD_REGISTER_TAIL_DDL, schema_functions

QUARANTINE_DDL = (
    """
CREATE TABLE location_quarantine_holds (
    id INTEGER PRIMARY KEY,
    location_code TEXT NOT NULL,
    zone_kind TEXT NOT NULL DEFAULT 'quality'
        CHECK (zone_kind IN ('quality', 'pest', 'temperature', 'damage', 'other')),
    reason TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    review_by TEXT NOT NULL DEFAULT '',
"""
    + HOLD_REGISTER_TAIL_DDL
    + """    CHECK (location_code <> ''),
    CHECK (reason <> ''),
    CHECK ((status = 'released') = (released_at <> ''))
);
CREATE UNIQUE INDEX idx_location_quarantine_holds_active_identity
    ON location_quarantine_holds(location_code)
    WHERE status = 'active';
CREATE INDEX idx_location_quarantine_holds_location_status
    ON location_quarantine_holds(location_code, status, created_at);
"""
)

QUARANTINE_TABLES: tuple[str, ...] = ("location_quarantine_holds",)


apply_quarantine_schema, quarantine_present, require_quarantine_schema = schema_functions(
    name="quarantine",
    label="location quarantine holds",
    table_label="quarantine-hold",
    tables=QUARANTINE_TABLES,
    ddl=QUARANTINE_DDL,
    missing=(
        "location quarantine hold table is missing from this database; "
        "upgrade Frostline so the quarantine migration runs"
    ),
)
