"""Schema for the sensor hold register.

Wired into the numbered migrations as migration 70 (after dock
door holds 69). :func:`apply_sensorhold_schema` creates the
table directly (that is how the tests build their databases)
and service entry points
call :func:`require_sensorhold_schema` so an older database fails
with a typed error instead of a raw sqlite message. The
reading-side refusal alone tolerates the missing table, so a
pre-migration database keeps recording readings as before.

One new table is created; nothing existing is altered. A sensor
hold records that one sensor's readings must not be trusted --
calibration overdue, drift against its pair, a damaged probe, a
lost link -- with the category, the severity, the reason, and an
optional review date kept on the record. The sensor is keyed by
code text with no foreign key, the same shape door holds use, so
a hold can be recorded before the sensor register exists; when
the register is present the service checks the sensor is real.

At most one hold per sensor is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the sensor for a later hold. Timestamps are stored as UTC
ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

SENSORHOLD_DDL = hold_register_ddl(
    table="sensor_holds",
    code_field="sensor_code",
    categories=(
        "calibration",
        "drift",
        "damage",
        "communication",
        "power",
        "other",
    ),
)

SENSORHOLD_TABLES: tuple[str, ...] = ("sensor_holds",)


apply_sensorhold_schema, sensorhold_present, require_sensorhold_schema = schema_functions(
    name="sensorhold",
    label="sensor holds",
    table_label="sensor hold",
    tables=SENSORHOLD_TABLES,
    ddl=SENSORHOLD_DDL,
    missing=(
        "sensor hold table is missing from this database; "
        "upgrade Frostline so the sensor-hold migration runs"
    ),
)
