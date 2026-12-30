"""The per-test database copy must match a database built from scratch."""

from __future__ import annotations

import sqlite3

from frostline import db as db_module


def _schema_dump(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    return [(row[0], row[1], row[2], row[3]) for row in rows]


def test_copy_schema_matches_fresh_database(conn: sqlite3.Connection) -> None:
    fresh = db_module.connect(":memory:")
    try:
        assert _schema_dump(conn) == _schema_dump(fresh)
        assert db_module.schema_version(conn) == db_module.schema_version(fresh)
        for pragma in ("foreign_keys", "busy_timeout"):
            copied = conn.execute(f"PRAGMA {pragma}").fetchone()[0]
            original = fresh.execute(f"PRAGMA {pragma}").fetchone()[0]
            assert copied == original
    finally:
        fresh.close()


def test_copy_is_isolated_from_the_template(
    conn: sqlite3.Connection, template_db: sqlite3.Connection
) -> None:
    conn.execute("INSERT INTO settings (key, value) VALUES ('template-probe', 'x')")
    conn.commit()
    row = template_db.execute("SELECT value FROM settings WHERE key = 'template-probe'").fetchone()
    assert row is None
