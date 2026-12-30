"""Schema for the dock door access-hold register.

Wired into the numbered migrations as migration 69, after
chamber access holds (68).
:func:`apply_doorhold_schema` creates the table directly (that
is how the tests build their databases) and service entry points
call :func:`require_doorhold_schema` so an older database fails
with a typed error instead of a raw sqlite message. The
booking-side refusal alone tolerates the missing table, so a
pre-migration database keeps booking doors as before.

One new table is created; nothing existing is altered. An access
hold records that one dock door is fenced off from bookings and
truck movements -- a damaged leveller, a torn seal, a security
incident, a spill on the apron -- with the category, the
severity, the reason, and an optional review date kept on the
record. The door is keyed by code text with no foreign key, the
same shape chamber holds use, so a hold can be recorded before
the door register exists; when the register is present the
service checks the door is real.

At most one hold per door is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the door for a later hold. Timestamps are stored as UTC
ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

DOORHOLD_DDL = hold_register_ddl(
    table="dock_door_holds",
    code_field="door_code",
    categories=(
        "safety",
        "maintenance",
        "damage",
        "security",
        "contamination",
        "other",
    ),
)

DOORHOLD_TABLES: tuple[str, ...] = ("dock_door_holds",)


apply_doorhold_schema, doorhold_present, require_doorhold_schema = schema_functions(
    name="doorhold",
    label="dock door access holds",
    table_label="dock door access-hold",
    tables=DOORHOLD_TABLES,
    ddl=DOORHOLD_DDL,
    missing=(
        "dock door access hold table is missing from this database; "
        "upgrade Frostline so the door-hold migration runs"
    ),
)
