"""Schema for public-holiday import packs.

Wired into the numbered migrations as migration 59.
:func:`apply_holidaypack_schema` creates the tables directly (that
is how the tests build their databases), and service entry points
call :func:`require_holidaypack_schema` so an older database fails
with a typed error instead of a raw sqlite message.

Two new tables are created; nothing existing is altered. A pack is
a named, reusable set of public-holiday dates (one country's or
region's published calendar for a year, say) kept apart from the
live holiday calendar: defining or editing a pack changes no
calendar until the pack is applied, and applying copies its entries
into the ``holidays`` table, globally or for one site. Entries are
keyed by the pack's code text with no foreign key, the same shape
site opening hours use, so a pack can be defined before any site
exists.

Dates are stored as ``YYYY-MM-DD`` text and timestamps as UTC ISO
strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

HOLIDAYPACK_DDL = """
CREATE TABLE holiday_packs (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (code <> ''),
    CHECK (name <> '')
);
CREATE UNIQUE INDEX idx_holiday_packs_code
    ON holiday_packs(code);
CREATE TABLE holiday_pack_entries (
    id INTEGER PRIMARY KEY,
    pack_code TEXT NOT NULL,
    holiday_date TEXT NOT NULL,
    name TEXT NOT NULL,
    recurring INTEGER NOT NULL DEFAULT 0 CHECK (recurring IN (0, 1)),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (pack_code <> ''),
    CHECK (holiday_date <> ''),
    CHECK (name <> '')
);
CREATE UNIQUE INDEX idx_holiday_pack_entries_identity
    ON holiday_pack_entries(pack_code, holiday_date, name COLLATE NOCASE);
CREATE INDEX idx_holiday_pack_entries_pack
    ON holiday_pack_entries(pack_code, holiday_date);
"""

HOLIDAYPACK_TABLES: tuple[str, ...] = ("holiday_packs", "holiday_pack_entries")


apply_holidaypack_schema, holidaypack_present, require_holidaypack_schema = schema_functions(
    name="holidaypack",
    label="holiday packs",
    table_label="holiday-pack",
    tables=HOLIDAYPACK_TABLES,
    ddl=HOLIDAYPACK_DDL,
    missing=(
        "holiday pack tables are missing from this database; "
        "upgrade Frostline so the holiday packs migration runs"
    ),
    plural=True,
)
