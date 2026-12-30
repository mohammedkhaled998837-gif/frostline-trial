"""Indexes for audit-trail inspection queries (round 7, unit 8).

The base schema indexes ``audit_log`` by ``(entity, entity_id)`` and
``created_at`` only, so the inspection queries in
:mod:`frostline.audit_query` scanned the whole trail whenever they
filtered or grouped by actor or action. The two composite indexes
here follow those query patterns:

- ``idx_audit_actor_created`` serves the exact-actor filter
  (``actor = ?``), actor-plus-window filters (``actor = ? AND
  created_at >= ?``), and the summary's busiest-actors grouping
  (``GROUP BY actor``) as a covering index.
- ``idx_audit_action_created`` serves action-plus-window filters and
  the summary's ``GROUP BY action`` / action taxonomy grouping.

Prefix filters (``actor LIKE 'ops-%'``, ``action LIKE 'order.%'``)
deliberately do *not* become index searches: SQLite's default
case-insensitive ``LIKE`` cannot range-scan a BINARY-collated index,
and the application does not set ``PRAGMA case_sensitive_like``.
What the indexes still buy those queries is a covering-index scan
instead of a table scan (no row lookups). Turning prefix filters
into searches would take a range rewrite in ``audit_query`` or a
case-sensitivity decision in ``db.connect``; both are follow-ups,
not silently assumed here. ``tests/test_audit_indexes.py`` pins the
actual plans on seeded data.

The DDL is wired into the numbered migrations in
``db_migrations.py``, so a migrated database already carries both
indexes. :func:`apply_audit_indexes` remains for applying them
directly (the tests drop and re-apply to pin that cycle).

Every statement is ``CREATE INDEX IF NOT EXISTS`` over the v1
``audit_log`` table, so the migration is safe and idempotent on any
schema version.
"""

from __future__ import annotations

import sqlite3

AUDIT_INDEXES_DDL = """
CREATE INDEX IF NOT EXISTS idx_audit_actor_created
    ON audit_log(actor, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_action_created
    ON audit_log(action, created_at);
"""

AUDIT_INDEX_NAMES = (
    "idx_audit_actor_created",
    "idx_audit_action_created",
)

__all__ = [
    "AUDIT_INDEXES_DDL",
    "AUDIT_INDEX_NAMES",
    "apply_audit_indexes",
    "audit_indexes_present",
]


def apply_audit_indexes(conn: sqlite3.Connection) -> None:
    """Create the audit inspection indexes if they do not exist yet."""
    conn.executescript(AUDIT_INDEXES_DDL)
    conn.commit()


def audit_indexes_present(conn: sqlite3.Connection) -> bool:
    """True when every audit inspection index exists on this database."""
    placeholders = ", ".join("?" for _ in AUDIT_INDEX_NAMES)
    row = conn.execute(
        f"SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' "  # noqa: S608
        f"AND name IN ({placeholders})",
        AUDIT_INDEX_NAMES,
    ).fetchone()
    return bool(row) and int(row[0]) == len(AUDIT_INDEX_NAMES)
