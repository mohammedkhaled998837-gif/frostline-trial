"""Schema for site time zones and opening hours.

The DDL is migration 58 in the append-only ``_DDL`` tuple in
``db_migrations.py``. :func:`apply_sitehours_schema` also creates
the tables directly (that is how the tests build their databases),
and service entry points call :func:`require_sitehours_schema` so
an older database fails with a typed error instead of a raw sqlite
message.

Two new tables are created; nothing existing is altered. A profile
row pins one site code to the IANA time zone its opening hours are
read in. An hours row is one weekday's opening window in that local
time: ``weekday`` is 0 for Monday through 6 for Sunday, and the
window is half-open, so the site is open at ``opens_at`` and closed
again at ``closes_at``. A close earlier than the open is an
overnight window that runs into the next local day (a 22:00-06:00
night shift); ``24:00`` is accepted as a close only, for a window
that ends exactly at midnight. A weekday with no row is closed.

The profile time zone is authoritative for opening-hours checks. It
defaults from the site register when a profile is first created, but
changing it here does not rewrite the register, and changing the
register does not move hours that were already published.

Times are stored as canonical ``HH:MM`` local wall-clock text and
timestamps as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

SITEHOURS_DDL = """
CREATE TABLE site_hours_profiles (
    id INTEGER PRIMARY KEY,
    site_code TEXT NOT NULL,
    timezone TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (site_code <> ''),
    CHECK (timezone <> '')
);
CREATE UNIQUE INDEX idx_site_hours_profile_site
    ON site_hours_profiles(site_code);
CREATE TABLE site_opening_hours (
    id INTEGER PRIMARY KEY,
    site_code TEXT NOT NULL,
    weekday INTEGER NOT NULL,
    opens_at TEXT NOT NULL,
    closes_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (site_code <> ''),
    CHECK (weekday BETWEEN 0 AND 6),
    CHECK (opens_at <> ''),
    CHECK (closes_at <> ''),
    CHECK (opens_at <> closes_at)
);
CREATE UNIQUE INDEX idx_site_opening_hours_day
    ON site_opening_hours(site_code, weekday);
"""

SITEHOURS_TABLES: tuple[str, ...] = ("site_hours_profiles", "site_opening_hours")


apply_sitehours_schema, sitehours_present, require_sitehours_schema = schema_functions(
    name="sitehours",
    label="site hours",
    table_label="site-hours",
    tables=SITEHOURS_TABLES,
    ddl=SITEHOURS_DDL,
    missing=(
        "site hours tables are missing from this database; "
        "upgrade Frostline so the site hours migration runs"
    ),
    plural=True,
)
