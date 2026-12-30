"""Schema for the chamber access-hold register.

Wired as migration 68, after supplier quality holds (67).
:func:`apply_chamberhold_schema` creates the table directly
(that is how the tests build their databases) and service entry
points call :func:`require_chamberhold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The movement-side refusal alone tolerates the missing
table, so a pre-migration database keeps moving stock as before.

One new table is created; nothing existing is altered. An access
hold records that one chamber is fenced off from entry and stock
movement -- a safety finding, a refrigerant leak, contamination,
a security incident, overdue calibration -- with the category,
the severity, the reason, and an optional review date kept on
the record. The chamber is keyed by code text with no foreign
key, the same shape supplier holds use, so a hold can be
recorded before the chamber register exists; when the register
is present the service checks the chamber is real.

At most one hold per chamber is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the chamber for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

CHAMBERHOLD_DDL = hold_register_ddl(
    table="chamber_access_holds",
    code_field="chamber_code",
    categories=(
        "safety",
        "maintenance",
        "contamination",
        "security",
        "calibration",
        "other",
    ),
)

CHAMBERHOLD_TABLES: tuple[str, ...] = ("chamber_access_holds",)


apply_chamberhold_schema, chamberhold_present, require_chamberhold_schema = schema_functions(
    name="chamberhold",
    label="chamber access holds",
    table_label="chamber access-hold",
    tables=CHAMBERHOLD_TABLES,
    ddl=CHAMBERHOLD_DDL,
    missing=(
        "chamber access hold table is missing from this database; "
        "upgrade Frostline so the chamber-hold migration runs"
    ),
)
