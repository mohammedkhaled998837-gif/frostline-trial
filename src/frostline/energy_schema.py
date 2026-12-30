"""Schema for the energy unit (meters, readings, tariffs).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`ENERGY_DDL` as migration 6 in ``db_migrations.py`` and
bumps ``SCHEMA_VERSION`` to 6::

    from frostline.energy_schema import ENERGY_DDL

    MIGRATION_6 = ENERGY_DDL
    MIGRATIONS = (..., (6, MIGRATION_6))   # and SCHEMA_VERSION = 6

Until that lands, :func:`apply_energy_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_energy_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. A meter points at exactly
one chamber or one site, readings point at their meter, and tariffs
stand alone; nothing existing is altered, so the script is safe on
any schema v5 database (sites must exist for the ``site_id`` foreign
key target).

Cumulative readings are stored as exact integer milli-kWh
(``1234567`` means a dial reading of 1234.567 kWh), the same
milli-unit discipline temperatures use, so consumption and cost
arithmetic never touches a float.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

ENERGY_DDL = """
CREATE TABLE energy_meters (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    chamber_id INTEGER REFERENCES chambers(id),
    site_id INTEGER REFERENCES sites(id),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    serial_number TEXT NOT NULL DEFAULT '',
    installed_on TEXT NOT NULL DEFAULT '',
    retired_on TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK ((chamber_id IS NULL) <> (site_id IS NULL)),
    CHECK (installed_on = '' OR retired_on = '' OR retired_on >= installed_on),
    CHECK (status <> 'retired' OR retired_on <> '')
);
CREATE INDEX idx_energy_meters_chamber
    ON energy_meters(chamber_id, status);
CREATE INDEX idx_energy_meters_site
    ON energy_meters(site_id, status);

CREATE TABLE energy_meter_readings (
    id INTEGER PRIMARY KEY,
    meter_id INTEGER NOT NULL REFERENCES energy_meters(id),
    read_at TEXT NOT NULL,
    cumulative_milli_kwh INTEGER NOT NULL CHECK (cumulative_milli_kwh >= 0),
    reading_kind TEXT NOT NULL DEFAULT 'normal'
        CHECK (reading_kind IN ('normal', 'reset', 'replacement')),
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    UNIQUE (meter_id, read_at)
);
CREATE INDEX idx_energy_readings_meter_time
    ON energy_meter_readings(meter_id, read_at);

CREATE TABLE energy_tariffs (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    cents_per_kwh INTEGER NOT NULL CHECK (cents_per_kwh >= 0),
    effective_from TEXT NOT NULL,
    effective_to TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (effective_to = '' OR effective_to >= effective_from)
);
CREATE INDEX idx_energy_tariffs_effective
    ON energy_tariffs(effective_from, effective_to);
"""

ENERGY_TABLES: tuple[str, ...] = (
    "energy_meters",
    "energy_meter_readings",
    "energy_tariffs",
)


apply_energy_schema, energy_present, require_energy_schema = schema_functions(
    name="energy",
    label="energy",
    table_label="energy",
    tables=ENERGY_TABLES,
    ddl=ENERGY_DDL,
    missing=(
        "energy tables are missing from this database; "
        "upgrade Frostline so the energy migration runs"
    ),
    plural=True,
)
