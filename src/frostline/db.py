"""SQLite storage: connection handling and schema migrations.

One database file holds the whole warehouse. The schema is created by
numbered migrations (see ``db_migrations``) that run in order and are
recorded in ``schema_migrations``; a database from a newer Frostline
is refused rather than silently misread. Foreign keys are always on,
and the journal mode is WAL so a report can read while a handheld
writes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from frostline.db_migrations import MIGRATION_1 as _MIGRATION_1
from frostline.db_migrations import MIGRATION_2 as _MIGRATION_2
from frostline.db_migrations import MIGRATIONS, SCHEMA_VERSION
from frostline.errors import DatabaseError
from frostline.sql_identifiers import quoted_identifier
from frostline.timeutil import now_ts

__all__ = [
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "_MIGRATION_1",
    "_MIGRATION_2",
    "connect",
    "fetch_all",
    "fetch_one",
    "get_setting",
    "integrity_check",
    "migrate",
    "schema_version",
    "set_setting",
    "table_counts",
    "transaction",
]


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a database, creating and migrating it when needed.

    ``:memory:`` is supported for tests. Parent directories are created
    so ``--db data/warehouse.db`` works on a fresh machine.
    """
    expanded = str(path) if str(path) == ":memory:" else str(Path(path).expanduser())
    if expanded != ":memory:":
        parent = Path(expanded).parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(expanded)
    except sqlite3.Error as exc:
        raise DatabaseError(f"cannot open database {path}: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        migrate(conn)
    except sqlite3.Error as exc:
        conn.close()
        raise DatabaseError(f"cannot open database {path}: {exc}") from exc
    except BaseException:
        conn.close()
        raise
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; return the resulting schema version."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
    current = int(row["v"]) if row is not None and row["v"] is not None else 0
    if current > SCHEMA_VERSION:
        raise DatabaseError(
            f"database schema version {current} is newer than this Frostline "
            f"supports ({SCHEMA_VERSION}); upgrade Frostline before opening it"
        )
    for version, script in MIGRATIONS:
        if version <= current:
            continue
        try:
            with conn:
                conn.executescript(script)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, now_ts()),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"migration {version} failed: {exc}") from exc
        current = version
    return current


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
    if row is None or row["v"] is None:
        return 0
    return int(row["v"])


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block atomically: commit on success, roll back on error.

    Services wrap each business operation in one transaction so a
    half-picked order or a half-posted invoice can never persist.

    The transaction opens with ``BEGIN IMMEDIATE`` so writers are
    serialized from the first statement: a second writer waits (up
    to ``busy_timeout``) instead of reading state the first writer is
    about to change and then colliding with a CHECK constraint.
    Nested blocks join the outer transaction; only the outermost
    block commits or rolls back.
    """
    if conn.in_transaction:
        yield conn
        return
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as exc:
        raise DatabaseError(f"cannot start transaction: {exc}") from exc
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def fetch_one(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()
) -> sqlite3.Row | None:
    """One row for a query, or None; typed for strict callers."""
    row: sqlite3.Row | None = conn.execute(sql, params).fetchone()
    return row


def fetch_all(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()
) -> list[sqlite3.Row]:
    """All rows for a query as a list; typed for strict callers."""
    rows: list[sqlite3.Row] = conn.execute(sql, params).fetchall()
    return rows


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Row counts for every user table, for health checks and backups."""
    names = [
        str(row["name"])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    counts: dict[str, int] = {}
    for name in names:
        # Names come from sqlite_master; quote so an odd existing
        # table name is counted, never executed.
        row = conn.execute(f"SELECT COUNT(*) AS n FROM {quoted_identifier(name)}").fetchone()  # noqa: S608
        counts[name] = int(row["n"])
    return counts


def integrity_check(conn: sqlite3.Connection) -> list[str]:
    """Return SQLite integrity problems; an empty list means healthy."""
    problems = [
        str(row[0]) for row in conn.execute("PRAGMA integrity_check") if str(row[0]).lower() != "ok"
    ]
    problems.extend(
        f"foreign key violation in {row[0]} row {row[1]}"
        for row in conn.execute("PRAGMA foreign_key_check")
    )
    return problems
