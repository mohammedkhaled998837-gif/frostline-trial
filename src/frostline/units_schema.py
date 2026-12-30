"""Schema for the units-of-measure registry.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`UNITS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.units_schema import UNITS_DDL

    _DDL = (..., UNITS_DDL)

Until that lands, :func:`apply_units_schema` creates the table
directly (that is how the tests build their databases), and service
entry points call :func:`require_units_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only one new table and its indexes are created; nothing existing is
altered. Each row is one unit of measure: a short code (``kg``,
``lb``, ``ml``, ``dz``), the dimension it measures (mass, volume, or
count), and its exact size relative to that dimension's base unit
(kilogram, litre, each) as a reduced rational ``factor_num`` /
``factor_den`` -- one pound is exactly 45359237/100000000 kilograms,
never a rounded decimal. Units are retired, never deleted, and a
code is never recycled: a quantity recorded against a unit must
keep meaning the same thing for as long as the record is read.

Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

UNITS_DDL = """
CREATE TABLE units_of_measure (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    dimension TEXT NOT NULL CHECK (dimension IN ('mass', 'volume', 'count')),
    factor_num INTEGER NOT NULL CHECK (factor_num > 0),
    factor_den INTEGER NOT NULL CHECK (factor_den > 0),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    retired_at TEXT NOT NULL DEFAULT '',
    retired_reason TEXT NOT NULL DEFAULT '',
    CHECK (code <> ''),
    CHECK (name <> ''),
    CHECK (status <> 'retired' OR retired_at <> ''),
    CHECK (status <> 'active' OR retired_at = '')
);
CREATE UNIQUE INDEX idx_units_of_measure_code
    ON units_of_measure(code COLLATE NOCASE);
CREATE INDEX idx_units_of_measure_dimension
    ON units_of_measure(dimension, status, code);
"""

UNITS_TABLES: tuple[str, ...] = ("units_of_measure",)


apply_units_schema, units_present, require_units_schema = schema_functions(
    name="units",
    label="units",
    table_label="units",
    tables=UNITS_TABLES,
    ddl=UNITS_DDL,
    missing=(
        "unit tables are missing from this database; upgrade Frostline so the units migration runs"
    ),
)
