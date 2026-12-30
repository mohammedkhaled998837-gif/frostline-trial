"""Schema for sensor calibration reminder rules.

Wired into the numbered migrations as migration 62 (after
defrost schedules); :func:`apply_calibremind_schema`
also creates the tables directly (that is how the tests build
their databases), and service entry points call
:func:`require_calibremind_schema` so an older database fails
with a typed error instead of a raw sqlite message.

Two new tables are created; nothing existing is altered. A rule
pins one sensor type (``TEMPERATURE``, ``HUMIDITY``, ...) to a
calibration interval in days and how many days before the due
moment reminders start. Sensors carry no type column of their
own, so an assignment row says which type one sensor code is;
the due list then reads the sensor's last calibration from the
register when it exists. Codes are stored as canonical text
with no foreign keys, the same shape defrost schedules use, so
rules and assignments can be recorded before the sensor
register exists. Timestamps are stored as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CALIBREMIND_DDL = """
CREATE TABLE calibration_reminder_rules (
    id INTEGER PRIMARY KEY,
    sensor_type TEXT NOT NULL,
    interval_days INTEGER NOT NULL
        CHECK (interval_days BETWEEN 1 AND 3650),
    warn_before_days INTEGER NOT NULL DEFAULT 30
        CHECK (warn_before_days BETWEEN 0 AND 365),
    note TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (sensor_type <> ''),
    CHECK (warn_before_days <= interval_days)
);
CREATE UNIQUE INDEX idx_calibration_reminder_rule_type
    ON calibration_reminder_rules(sensor_type);
CREATE TABLE calibration_reminder_assignments (
    id INTEGER PRIMARY KEY,
    sensor_code TEXT NOT NULL,
    sensor_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (sensor_code <> '' AND sensor_type <> '')
);
CREATE UNIQUE INDEX idx_calibration_reminder_assignment_sensor
    ON calibration_reminder_assignments(sensor_code);
CREATE INDEX idx_calibration_reminder_assignment_type
    ON calibration_reminder_assignments(sensor_type, sensor_code);
"""

CALIBREMIND_TABLES: tuple[str, ...] = (
    "calibration_reminder_rules",
    "calibration_reminder_assignments",
)


apply_calibremind_schema, calibremind_present, require_calibremind_schema = schema_functions(
    name="calibremind",
    label="calibration reminders",
    table_label="reminder",
    tables=CALIBREMIND_TABLES,
    ddl=CALIBREMIND_DDL,
    missing=(
        "calibration reminder tables are missing from this database; "
        "upgrade Frostline so the calibration reminder migration runs"
    ),
    plural=True,
)
