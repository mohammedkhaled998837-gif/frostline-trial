"""Schema for multi-site operation (migration 3).

Frostline started as one warehouse in one file. A site is a physical
cold store; chambers optionally belong to a site, so a database that
never adopts sites keeps working exactly as before (every chamber
simply has no site). Inter-site transfers move lot units between
locations at two different sites through an explicit in-transit state.

This module owns the migration DDL so the multi-site services and
their tests can create the tables without touching the migration
registry. To wire it into the numbered migrations, append
``(3, MIGRATION_3_SQL)`` to ``MIGRATIONS`` in the migrations module
and raise ``SCHEMA_VERSION`` to 3; the SQL below is written to run
once, in order, against a version-2 database.

``apply_migration_3`` is the idempotent twin used by tests (and safe
for a builder to call by hand): it creates whatever is missing and
leaves existing tables and the ``chambers.site_id`` column alone.
"""

from __future__ import annotations

import sqlite3

# One statement per entry so apply_migration_3 can skip the pieces a
# database already has; MIGRATION_3_SQL joins them for the registry.
MIGRATION_3_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS sites (
        id INTEGER PRIMARY KEY,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        timezone TEXT NOT NULL DEFAULT 'UTC',
        city TEXT NOT NULL DEFAULT '',
        country TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'inactive', 'closed')),
        created_at TEXT NOT NULL
    )
    """,
    # Chambers predate sites; the column is nullable so unassigned
    # chambers (the whole pre-site database) remain valid.
    "ALTER TABLE chambers ADD COLUMN site_id INTEGER REFERENCES sites(id)",
    "CREATE INDEX IF NOT EXISTS idx_chambers_site ON chambers(site_id)",
    """
    CREATE TABLE IF NOT EXISTS site_transfers (
        id INTEGER PRIMARY KEY,
        reference TEXT NOT NULL UNIQUE,
        from_site_id INTEGER NOT NULL REFERENCES sites(id),
        to_site_id INTEGER NOT NULL REFERENCES sites(id),
        status TEXT NOT NULL DEFAULT 'draft'
            CHECK (status IN ('draft', 'dispatched', 'partially_received',
                              'received', 'cancelled')),
        carrier TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        dispatched_at TEXT NOT NULL DEFAULT '',
        closed_at TEXT NOT NULL DEFAULT '',
        CHECK (from_site_id != to_site_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_site_transfers_from ON site_transfers(from_site_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_site_transfers_to ON site_transfers(to_site_id, status)",
    """
    CREATE TABLE IF NOT EXISTS site_transfer_lines (
        id INTEGER PRIMARY KEY,
        transfer_id INTEGER NOT NULL REFERENCES site_transfers(id),
        lot_id INTEGER NOT NULL REFERENCES lots(id),
        from_location_id INTEGER NOT NULL REFERENCES locations(id),
        to_location_id INTEGER NOT NULL REFERENCES locations(id),
        qty_planned INTEGER NOT NULL CHECK (qty_planned > 0),
        qty_dispatched INTEGER NOT NULL DEFAULT 0 CHECK (qty_dispatched >= 0),
        qty_received INTEGER NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
        qty_damaged INTEGER NOT NULL DEFAULT 0 CHECK (qty_damaged >= 0),
        qty_short INTEGER NOT NULL DEFAULT 0 CHECK (qty_short >= 0),
        UNIQUE (transfer_id, lot_id, from_location_id, to_location_id),
        CHECK (qty_dispatched <= qty_planned),
        CHECK (qty_received + qty_damaged + qty_short <= qty_dispatched)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_site_transfer_lines_transfer "
    "ON site_transfer_lines(transfer_id)",
    "CREATE INDEX IF NOT EXISTS idx_site_transfer_lines_lot ON site_transfer_lines(lot_id)",
)

MIGRATION_3_SQL = ";\n".join(statement.strip() for statement in MIGRATION_3_STATEMENTS) + ";\n"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _chambers_has_site_id(conn: sqlite3.Connection) -> bool:
    return any(str(row[1]) == "site_id" for row in conn.execute("PRAGMA table_info(chambers)"))


def apply_migration_3(conn: sqlite3.Connection) -> None:
    """Create the multi-site tables if missing; safe to call twice.

    Call outside a transaction: DDL here is applied statement by
    statement and committed, mirroring how the migration runner
    applies ``MIGRATION_3_SQL``. On a database already migrated to
    version 3 this is a no-op.
    """
    for statement in MIGRATION_3_STATEMENTS:
        if statement.lstrip().upper().startswith("ALTER TABLE") and _chambers_has_site_id(conn):
            continue
        conn.execute(statement)
    conn.commit()


def sites_schema_present(conn: sqlite3.Connection) -> bool:
    """Whether the multi-site tables exist (migration 3 applied)."""
    return (
        _table_exists(conn, "sites")
        and _table_exists(conn, "site_transfers")
        and _table_exists(conn, "site_transfer_lines")
        and _chambers_has_site_id(conn)
    )
