"""Schema for the vehicle hold register.

Wired into the numbered migrations as migration 74 (after
asset holds 73). :func:`apply_vehiclehold_schema` creates the
table directly (that is how the tests build their databases)
and service entry points call :func:`require_vehiclehold_schema`
so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps dispatching vehicles
as before.

One new table is created; nothing existing is altered. A
vehicle hold records that one yard vehicle -- a trailer or
container named by its plate -- must not be dispatched, loaded,
or moved: a cracked landing leg, a reefer that will not hold
setpoint, an inspection overdue. The category, the severity,
the reason, and an optional review date are kept on the record.
It is the roadworthiness fence; retiring the vehicle is the
separate end-of-life state, and a hold never retires, moves, or
reassigns anything by itself. The vehicle is keyed by plate
text with no foreign key, the same identifier transport routes
already use, so a hold can be recorded before the yard register
exists; when the register is present the service checks the
vehicle is real.

At most one hold per vehicle is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the vehicle for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

VEHICLEHOLD_DDL = hold_register_ddl(
    table="vehicle_holds",
    code_field="vehicle_plate",
    categories=(
        "safety",
        "maintenance",
        "damage",
        "documentation",
        "inspection",
        "other",
    ),
)

VEHICLEHOLD_TABLES: tuple[str, ...] = ("vehicle_holds",)


apply_vehiclehold_schema, vehiclehold_present, require_vehiclehold_schema = schema_functions(
    name="vehiclehold",
    label="vehicle holds",
    table_label="vehicle hold",
    tables=VEHICLEHOLD_TABLES,
    ddl=VEHICLEHOLD_DDL,
    missing=(
        "vehicle hold table is missing from this database; "
        "upgrade Frostline so the vehicle-hold migration runs"
    ),
)
