"""Plan tests for the audit inspection indexes.

Seeds a few thousand audit rows by direct SQL (test data, not
product code), then pins the ``EXPLAIN QUERY PLAN`` shape of the
queries :mod:`frostline.audit_query` actually runs: exact-actor and
actor-plus-window filters must SEARCH, the summary groupings must
read a covering index without a temp B-tree for the grouping, and
prefix filters must at least stay on the covering index.

The prefix expectation is deliberately honest: SQLite's default
case-insensitive ``LIKE`` cannot range-scan a BINARY index, and the
application does not set ``PRAGMA case_sensitive_like``, so
``actor LIKE 'ops-%'`` is a covering-index scan, not a search. If a
future change rewrites prefixes as ranges or flips the pragma,
these tests should be updated to pin the stronger plan.
"""

from __future__ import annotations

import sqlite3

from frostline.audit_indexes_schema import (
    apply_audit_indexes,
    audit_indexes_present,
)

ROWS = 6000
ACTORS = 40
ACTIONS = 25


def seed_audit(conn: sqlite3.Connection) -> None:
    rows = [
        (
            f"ops-{i % ACTORS:02d}",
            f"order.step{i % ACTIONS}",
            "order",
            str(i),
            "{}",
            f"2026-{(i % 12) + 1:02d}-15T00:00:00Z",
        )
        for i in range(ROWS)
    ]
    conn.executemany(
        "INSERT INTO audit_log "
        "(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()


def plan(conn: sqlite3.Connection, query: str, params: tuple[object, ...]) -> str:
    return " | ".join(str(row[3]) for row in conn.execute(f"EXPLAIN QUERY PLAN {query}", params))


def test_apply_is_idempotent_and_reported(conn: sqlite3.Connection) -> None:
    # A migrated database already carries the indexes; drop them so
    # the apply/report cycle is exercised from absent.
    assert audit_indexes_present(conn)
    conn.execute("DROP INDEX idx_audit_actor_created")
    conn.execute("DROP INDEX idx_audit_action_created")
    conn.commit()
    assert not audit_indexes_present(conn)
    apply_audit_indexes(conn)
    assert audit_indexes_present(conn)
    apply_audit_indexes(conn)  # IF NOT EXISTS: second run is a no-op
    assert audit_indexes_present(conn)


def test_exact_actor_filter_searches(conn: sqlite3.Connection) -> None:
    seed_audit(conn)
    apply_audit_indexes(conn)
    result = plan(
        conn,
        "SELECT id, actor, action, entity, entity_id, detail, created_at "
        "FROM audit_log WHERE actor = ? ORDER BY id DESC LIMIT 100 OFFSET 0",
        ("ops-07",),
    )
    assert "SEARCH audit_log USING INDEX idx_audit_actor_created" in result
    assert "SCAN audit_log" not in result


def test_actor_window_filter_searches_both_columns(
    conn: sqlite3.Connection,
) -> None:
    seed_audit(conn)
    apply_audit_indexes(conn)
    result = plan(
        conn,
        "SELECT COUNT(*) FROM audit_log WHERE actor = ? AND created_at >= ?",
        ("ops-07", "2026-06-01T00:00:00Z"),
    )
    assert (
        "SEARCH audit_log USING COVERING INDEX idx_audit_actor_created "
        "(actor=? AND created_at>?)" in result
    )


def test_summary_groupings_use_covering_indexes(
    conn: sqlite3.Connection,
) -> None:
    seed_audit(conn)
    apply_audit_indexes(conn)
    by_actor = plan(
        conn,
        "SELECT actor, COUNT(*) AS n FROM audit_log "
        "GROUP BY actor ORDER BY n DESC, actor ASC LIMIT 10",
        (),
    )
    assert "SCAN audit_log USING COVERING INDEX idx_audit_actor_created" in by_actor
    assert "USE TEMP B-TREE FOR GROUP BY" not in by_actor
    by_action = plan(
        conn,
        "SELECT action, COUNT(*) AS n FROM audit_log GROUP BY action ORDER BY n DESC, action ASC",
        (),
    )
    assert "SCAN audit_log USING COVERING INDEX idx_audit_action_created" in by_action
    assert "USE TEMP B-TREE FOR GROUP BY" not in by_action


def test_prefix_filters_stay_on_covering_index(
    conn: sqlite3.Connection,
) -> None:
    # Case-insensitive LIKE (the SQLite default; the app sets no
    # case_sensitive_like pragma) cannot range-scan a BINARY index,
    # so prefix filters scan the covering index rather than search
    # it. Pin that honestly: covering index, never the bare table.
    seed_audit(conn)
    apply_audit_indexes(conn)
    actor_prefix = plan(
        conn,
        "SELECT COUNT(*) FROM audit_log WHERE actor LIKE ? ESCAPE '\\'",
        ("ops-0%",),
    )
    assert "USING COVERING INDEX idx_audit_actor_created" in actor_prefix
    action_prefix = plan(
        conn,
        "SELECT COUNT(*) FROM audit_log WHERE action LIKE ? ESCAPE '\\'",
        ("order.step1%",),
    )
    assert "USING COVERING INDEX idx_audit_action_created" in action_prefix
