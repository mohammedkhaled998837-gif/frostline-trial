"""Filtered audit activity summary, split from ``audit_export``."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.audit_query import (
    AuditFilterKwargs,
    AuditFilters,
    _filter_clauses,
    _grouped_counts,
)
from frostline.validation import where_clause

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = ["summary_by_action"]


def summary_by_action(
    conn: sqlite3.Connection,
    **filter_kwargs: Unpack[AuditFilterKwargs],
) -> dict[str, Any]:
    """Filtered activity counts by action, entity, and actor.

    ``audit_query.summary`` covers a time window only; this summary
    takes the full filter set so an auditor can scope the counts to
    one actor or entity before exporting the matching chain.
    """
    clauses, params = _filter_clauses(AuditFilters(**filter_kwargs))
    where = where_clause(clauses)
    total_row = conn.execute(
        f"SELECT COUNT(*) AS n FROM audit_log {where}",  # noqa: S608
        params,
    ).fetchone()
    span = conn.execute(
        f"SELECT MIN(created_at) AS first_at, MAX(created_at) AS last_at "  # noqa: S608
        f"FROM audit_log {where}",
        params,
    ).fetchone()
    return {
        "total_entries": int(total_row["n"]),
        "first_at": span["first_at"],
        "last_at": span["last_at"],
        "by_action": _grouped_counts(conn, where, params, "action"),
        "by_entity": _grouped_counts(conn, where, params, "entity"),
        "by_actor": _grouped_counts(conn, where, params, "actor"),
    }
