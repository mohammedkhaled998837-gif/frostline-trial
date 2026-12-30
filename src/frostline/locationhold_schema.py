"""Schema for the location hold register.

Wired into the numbered migrations as migration 72 (after
customer holds 71).
:func:`apply_locationhold_schema` creates the table directly
(that is how the tests build their databases) and service entry
points call :func:`require_locationhold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps using locations as
before.

One new table is created; nothing existing is altered. A
location hold records that one storage slot must not be used --
a bent rack upright, a leaking sprinkler above the bay, a
security investigation -- with the category, the severity, the
reason, and an optional review date kept on the record. It is
the access fence; the location quarantine zone is the separate
stock-isolation fence, and either can be in force without the
other. The location is keyed by code text with no foreign key,
the same shape customer holds use, so a hold can be recorded
before the location register exists; when the register is
present the service checks the location is real.

At most one hold per location is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the location for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

LOCATIONHOLD_DDL = hold_register_ddl(
    table="location_holds",
    code_field="location_code",
    categories=(
        "safety",
        "maintenance",
        "structural",
        "security",
        "contamination",
        "other",
    ),
)

LOCATIONHOLD_TABLES: tuple[str, ...] = ("location_holds",)


apply_locationhold_schema, locationhold_present, require_locationhold_schema = schema_functions(
    name="locationhold",
    label="location holds",
    table_label="location hold",
    tables=LOCATIONHOLD_TABLES,
    ddl=LOCATIONHOLD_DDL,
    missing=(
        "location hold table is missing from this database; "
        "upgrade Frostline so the location-hold migration runs"
    ),
)
