"""Schema for temperature mapping studies and sensor calibration.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`MAPPING_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.mapping_schema import MAPPING_DDL

    MIGRATION_N = MAPPING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_mapping_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_mapping_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``chambers``
and ``sensors``.

Model notes:

- A mapping study proves a chamber holds its permitted band evenly.
  The protocol text records how the study was run (loaded or empty,
  door-opening regime, logger interval); the window bounds the
  evidence; ``tolerance_milli`` is the largest permitted spread
  between placement mean temperatures, and ``min_readings`` is the
  coverage each placement must reach before a verdict is honest.
- A placement is one logger position in the chamber. It may name a
  registered sensor (a fixed probe taking part) or stand alone as a
  temporary data logger identified by ``logger_code``; mapping
  loggers are usually borrowed for the study and never registered.
- Readings are evidence rows imported per placement. The unique
  index on (placement, recorded_at) makes re-importing the same
  logger file a no-op instead of double-counting samples.
- The calibration programme is a plan per sensor (interval,
  tolerance, provider) plus an append-only certificate ledger.
  ``as_found_milli`` is the signed error before adjustment and
  ``as_left_milli`` after; drift is measured against the previous
  certificate's as-left error. The sensor row's
  ``last_calibrated_at`` / ``calibration_due_at`` stay the summary
  every other report already reads; recording a certificate updates
  them in the same transaction.

Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet". Temperatures and errors are integer milli-degrees.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

MAPPING_DDL = """
CREATE TABLE mapping_studies (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    protocol TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'running', 'completed', 'cancelled')),
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    tolerance_milli INTEGER NOT NULL DEFAULT 2000
        CHECK (tolerance_milli BETWEEN 0 AND 20000),
    min_readings INTEGER NOT NULL DEFAULT 1 CHECK (min_readings >= 1),
    verdict TEXT NOT NULL DEFAULT ''
        CHECK (verdict IN ('', 'pass', 'fail')),
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (window_end > window_start),
    CHECK (status <> 'running' OR started_at <> ''),
    CHECK (status <> 'completed' OR (completed_at <> '' AND verdict <> '')),
    CHECK (status <> 'cancelled' OR cancelled_at <> ''),
    CHECK (verdict = '' OR status = 'completed')
);
CREATE INDEX idx_mapping_studies_chamber
    ON mapping_studies(chamber_id, window_start);
CREATE INDEX idx_mapping_studies_status ON mapping_studies(status);

CREATE TABLE mapping_placements (
    id INTEGER PRIMARY KEY,
    study_id INTEGER NOT NULL REFERENCES mapping_studies(id),
    sensor_id INTEGER REFERENCES sensors(id),
    label TEXT NOT NULL,
    logger_code TEXT NOT NULL DEFAULT '',
    zone TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT '',
    height_mm INTEGER CHECK (height_mm IS NULL OR height_mm >= 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (study_id, label)
);
CREATE INDEX idx_mapping_placements_study ON mapping_placements(study_id);
CREATE INDEX idx_mapping_placements_sensor ON mapping_placements(sensor_id);

CREATE TABLE mapping_readings (
    id INTEGER PRIMARY KEY,
    study_id INTEGER NOT NULL REFERENCES mapping_studies(id),
    placement_id INTEGER NOT NULL REFERENCES mapping_placements(id),
    recorded_at TEXT NOT NULL,
    temp_milli INTEGER NOT NULL
        CHECK (temp_milli BETWEEN -80000 AND 80000),
    source TEXT NOT NULL DEFAULT 'import'
        CHECK (source IN ('import', 'manual')),
    UNIQUE (placement_id, recorded_at)
);
CREATE INDEX idx_mapping_readings_study_time
    ON mapping_readings(study_id, recorded_at);
CREATE INDEX idx_mapping_readings_placement_time
    ON mapping_readings(placement_id, recorded_at);

CREATE TABLE sensor_calibration_plans (
    id INTEGER PRIMARY KEY,
    sensor_id INTEGER NOT NULL UNIQUE REFERENCES sensors(id),
    interval_days INTEGER NOT NULL DEFAULT 180
        CHECK (interval_days BETWEEN 1 AND 3650),
    tolerance_milli INTEGER NOT NULL DEFAULT 500
        CHECK (tolerance_milli BETWEEN 0 AND 20000),
    provider TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE sensor_calibrations (
    id INTEGER PRIMARY KEY,
    sensor_id INTEGER NOT NULL REFERENCES sensors(id),
    certificate_ref TEXT NOT NULL,
    calibrated_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    interval_days INTEGER NOT NULL CHECK (interval_days BETWEEN 1 AND 3650),
    as_found_milli INTEGER NOT NULL
        CHECK (as_found_milli BETWEEN -20000 AND 20000),
    as_left_milli INTEGER NOT NULL
        CHECK (as_left_milli BETWEEN -20000 AND 20000),
    tolerance_milli INTEGER NOT NULL
        CHECK (tolerance_milli BETWEEN 0 AND 20000),
    result TEXT NOT NULL CHECK (result IN ('pass', 'adjusted', 'fail')),
    provider TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (due_at > calibrated_at),
    CHECK (result <> 'pass' OR ABS(as_left_milli) <= tolerance_milli),
    CHECK (result <> 'adjusted'
           OR (ABS(as_found_milli) > tolerance_milli
               AND ABS(as_left_milli) <= tolerance_milli)),
    CHECK (result <> 'fail' OR ABS(as_left_milli) > tolerance_milli),
    UNIQUE (sensor_id, certificate_ref)
);
CREATE INDEX idx_sensor_calibrations_sensor_time
    ON sensor_calibrations(sensor_id, calibrated_at);
CREATE INDEX idx_sensor_calibrations_due ON sensor_calibrations(due_at);
"""

MAPPING_TABLES: tuple[str, ...] = (
    "mapping_studies",
    "mapping_placements",
    "mapping_readings",
    "sensor_calibration_plans",
    "sensor_calibrations",
)


apply_mapping_schema, mapping_present, require_mapping_schema = schema_functions(
    name="mapping",
    label="mapping",
    table_label="mapping",
    tables=MAPPING_TABLES,
    ddl=MAPPING_DDL,
    missing=(
        "mapping tables are missing from this database; "
        "upgrade Frostline so the mapping migration runs"
    ),
    plural=True,
)
