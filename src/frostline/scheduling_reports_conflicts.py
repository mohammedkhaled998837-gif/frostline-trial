"""Scheduling pending-conflicts report.

Split from ``scheduling_reports`` (coverage requirements and the
coverage report); ``scheduling_reports`` re-exports
``pending_conflicts_report`` so callers see one module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.scheduling_schema import require_scheduling_schema


def pending_conflicts_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Pending requests that clash with the published roster.

    Pending leave overlapping scheduled entries, and pending swaps
    whose entries are no longer both scheduled, so approvers can
    clear stale requests instead of discovering clashes one
    approval at a time.
    """
    require_scheduling_schema(conn)
    leave_rows = conn.execute(
        "SELECT l.number, l.kind, l.starts_on, l.ends_on, w.code AS worker_code, "
        "COUNT(e.id) AS entry_count FROM scheduling_leave_requests l "
        "JOIN labour_workers w ON w.id = l.worker_id "
        "LEFT JOIN scheduling_roster_entries e ON e.worker_id = l.worker_id "
        "AND e.status = 'scheduled' AND e.work_date BETWEEN l.starts_on AND l.ends_on "
        "WHERE l.status = 'pending' "
        "GROUP BY l.id ORDER BY l.starts_on, l.id"
    ).fetchall()
    swap_rows = conn.execute(
        "SELECT s.number, a.status AS entry_status, b.status AS other_status "
        "FROM scheduling_swap_requests s "
        "JOIN scheduling_roster_entries a ON a.id = s.entry_id "
        "JOIN scheduling_roster_entries b ON b.id = s.other_entry_id "
        "WHERE s.status = 'pending' ORDER BY s.created_at, s.id"
    ).fetchall()
    return {
        "pending_leave": [
            {
                "number": row["number"],
                "worker_code": row["worker_code"],
                "kind": row["kind"],
                "starts_on": row["starts_on"],
                "ends_on": row["ends_on"],
                "conflicting_entries": int(row["entry_count"]),
            }
            for row in leave_rows
        ],
        "pending_swaps": [
            {
                "number": row["number"],
                "entry_status": row["entry_status"],
                "other_entry_status": row["other_status"],
                "stale": row["entry_status"] != "scheduled" or row["other_status"] != "scheduled",
            }
            for row in swap_rows
        ],
    }
