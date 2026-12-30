"""Schema for the holiday calendar.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`HOLIDAYS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.holidays_schema import HOLIDAYS_DDL

    _DDL = (..., HOLIDAYS_DDL)

Until that lands, :func:`apply_holidays_schema` creates the table
directly (that is how the tests build their databases), and service
entry points call :func:`require_holidays_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only one new table and its indexes are created; nothing existing is
altered. A holiday is a named non-working day: either global (empty
``site_code``, applies at every site) or specific to one site, stored
by site code text with no foreign key, the same shape feature-flag
overrides use. A recurring holiday stores its first occurrence and
repeats on the same month and day every year after it; a 29 February
holiday is observed on 28 February in non-leap years.

Dates are stored as ``YYYY-MM-DD`` text and timestamps as UTC ISO
strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

HOLIDAYS_DDL = """
CREATE TABLE holidays (
    id INTEGER PRIMARY KEY,
    holiday_date TEXT NOT NULL,
    name TEXT NOT NULL,
    site_code TEXT NOT NULL DEFAULT '',
    recurring INTEGER NOT NULL DEFAULT 0 CHECK (recurring IN (0, 1)),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (holiday_date <> ''),
    CHECK (name <> '')
);
CREATE UNIQUE INDEX idx_holidays_identity
    ON holidays(holiday_date, site_code, name COLLATE NOCASE);
CREATE INDEX idx_holidays_site_date ON holidays(site_code, holiday_date);
"""

HOLIDAYS_TABLES: tuple[str, ...] = ("holidays",)


apply_holidays_schema, holidays_present, require_holidays_schema = schema_functions(
    name="holidays",
    label="holidays",
    table_label="holidays",
    tables=HOLIDAYS_TABLES,
    ddl=HOLIDAYS_DDL,
    missing=(
        "holiday tables are missing from this database; "
        "upgrade Frostline so the holidays migration runs"
    ),
)
