"""Schema for the container hold register.

Wired into the numbered migrations as migration 76 (after
pallet holds 75).
:func:`apply_containerhold_schema` creates the table directly
(that is how the tests build their databases) and service entry
points call :func:`require_containerhold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps handling containers
as before.

One new table is created; nothing existing is altered. A
container hold records that one container -- a dry or reefer
box named by its plate in the yard register -- must not be
stuffed, stripped, sealed, or released for loading: a reefer
box awaiting a customs examination, a container with a torn
door seal, a box held for a temperature excursion review. It
is the cargo fence; the vehicle hold is the separate
roadworthiness fence on dispatch, and retiring the vehicle is
the end-of-life state. A container hold never retires,
dispatches, or reassigns anything by itself. The container is
keyed by plate text with no foreign key, the same shape
vehicle holds use, so a hold can be recorded before the yard
register exists; when the register is present the service
checks the plate names a real container.

At most one hold per container is active at a time (the
partial unique index below); releasing it keeps the row for
history and frees the container for a later hold. Timestamps
are stored as UTC ISO strings and the review date as an ISO
calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

CONTAINERHOLD_DDL = hold_register_ddl(
    table="container_holds",
    code_field="container_plate",
    categories=(
        "safety",
        "damage",
        "contamination",
        "customs",
        "inspection",
        "documentation",
        "other",
    ),
)

CONTAINERHOLD_TABLES: tuple[str, ...] = ("container_holds",)


apply_containerhold_schema, containerhold_present, require_containerhold_schema = schema_functions(
    name="containerhold",
    label="container holds",
    table_label="container hold",
    tables=CONTAINERHOLD_TABLES,
    ddl=CONTAINERHOLD_DDL,
    missing=(
        "container hold table is missing from this database; "
        "upgrade Frostline so the container-hold migration runs"
    ),
)
