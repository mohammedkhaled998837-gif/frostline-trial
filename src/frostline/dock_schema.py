"""Schema for carrier dock appointments (doors, carriers, bookings).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`DOCK_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.dock_schema import DOCK_DDL

    MIGRATION_N = DOCK_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_dock_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_dock_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. A door optionally belongs
to a site; a carrier is the haulier whose truck shows up. An
appointment books one door for one carrier over a UTC window, and
the receipt or order it serves is stored as data (kind plus code)
rather than a foreign key, because the booking is often made from a
carrier portal reference before the receipt exists locally. Nothing
existing is altered, so the script is safe on any database that
already has ``sites``.

Detention money is exact integer cents: the rate is cents per minute
stored on the appointment, so a later rate change never reprices a
booking that was made under the old rate. Timestamps are stored UTC
ISO strings, empty string meaning "has not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import RETIRED_REGISTER_TAIL_DDL, schema_functions

DOCK_DDL = (
    """
CREATE TABLE dock_doors (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    site_id INTEGER REFERENCES sites(id),
    kind TEXT NOT NULL DEFAULT 'both'
        CHECK (kind IN ('inbound', 'outbound', 'both')),
"""
    + RETIRED_REGISTER_TAIL_DDL
    + """
CREATE TABLE dock_carriers (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'suspended', 'closed')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'closed' OR closed_at <> '')
);

CREATE TABLE dock_appointments (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    door_id INTEGER NOT NULL REFERENCES dock_doors(id),
    carrier_id INTEGER NOT NULL REFERENCES dock_carriers(id),
    kind TEXT NOT NULL CHECK (kind IN ('receive', 'ship')),
    status TEXT NOT NULL DEFAULT 'booked'
        CHECK (status IN ('booked', 'checked_in', 'loading', 'completed',
                          'no_show', 'cancelled')),
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    reference_kind TEXT NOT NULL DEFAULT ''
        CHECK (reference_kind IN ('', 'receipt', 'order')),
    reference_code TEXT NOT NULL DEFAULT '',
    detention_rate_cents_per_minute INTEGER NOT NULL DEFAULT 0
        CHECK (detention_rate_cents_per_minute >= 0),
    arrived_at TEXT NOT NULL DEFAULT '',
    loading_started_at TEXT NOT NULL DEFAULT '',
    departed_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (window_end > window_start),
    CHECK ((reference_kind = '') = (reference_code = '')),
    CHECK (status NOT IN ('checked_in', 'loading', 'completed')
           OR arrived_at <> ''),
    CHECK (status <> 'loading' OR loading_started_at <> ''),
    CHECK (status <> 'completed' OR departed_at <> ''),
    CHECK (status NOT IN ('completed', 'no_show', 'cancelled')
           OR closed_at <> '')
);
CREATE INDEX idx_dock_appointments_door_window
    ON dock_appointments(door_id, status, window_start, window_end);
CREATE INDEX idx_dock_appointments_carrier
    ON dock_appointments(carrier_id, window_start);
CREATE INDEX idx_dock_appointments_status_window
    ON dock_appointments(status, window_start);
"""
)

DOCK_TABLES: tuple[str, ...] = (
    "dock_doors",
    "dock_carriers",
    "dock_appointments",
)


apply_dock_schema, dock_present, require_dock_schema = schema_functions(
    name="dock",
    label="dock",
    table_label="dock",
    tables=DOCK_TABLES,
    ddl=DOCK_DDL,
    missing=(
        "dock tables are missing from this database; upgrade Frostline so the dock migration runs"
    ),
    plural=True,
)
