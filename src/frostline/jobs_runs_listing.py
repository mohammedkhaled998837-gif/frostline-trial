"""Reading the scheduled-job run ledger back.

Split from :mod:`frostline.jobs_runs` at the size seam;
``list_runs`` is re-exported there, so callers keep one import.
Ledger rows are presented fail-closed: a corrupt row is refused
rather than judged, the same presentation ``mark_run`` returns
for the row it just wrote.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all
from frostline.errors import DatabaseError, ValidationError
from frostline.jobs import MAX_DURATION_SECONDS, RUN_STATUSES, _clean_name
from frostline.jobs_schema import require_jobs_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import require_choice, require_pagination, where_clause

_RUN_SELECT = (
    "SELECT r.id, r.job_id, j.name AS job_name, r.status, r.started_at, "
    "r.finished_at, r.duration_seconds, r.manual, r.note, r.ran_by "
    "FROM scheduled_job_runs r JOIN scheduled_jobs j ON j.id = r.job_id"
)


def _present_run(row: sqlite3.Row) -> dict[str, Any]:
    """A ledger row as a dict, judged fail-closed when corrupt."""
    try:
        started = parse_ts(row["started_at"]) if isinstance(row["started_at"], str) else None
        finished = parse_ts(row["finished_at"]) if isinstance(row["finished_at"], str) else None
    except ValidationError:
        started = finished = None
    if (
        row["status"] not in RUN_STATUSES
        or row["manual"] not in (0, 1)
        or not isinstance(row["duration_seconds"], int)
        or not 0 <= int(row["duration_seconds"]) <= MAX_DURATION_SECONDS
        or started is None
        or finished is None
        or format_ts(started) != row["started_at"]
        or format_ts(finished) != row["finished_at"]
        or int((finished - started).total_seconds()) != int(row["duration_seconds"])
    ):
        raise DatabaseError(
            f"scheduled job run row {row['id']} is incoherent; refusing to judge it"
        )
    return {
        "id": int(row["id"]),
        "job_id": int(row["job_id"]),
        "job_name": str(row["job_name"]),
        "status": str(row["status"]),
        "started_at": str(row["started_at"]),
        "finished_at": str(row["finished_at"]),
        "duration_seconds": int(row["duration_seconds"]),
        "manual": bool(row["manual"]),
        "note": str(row["note"]),
        "ran_by": str(row["ran_by"]),
    }


def list_runs(
    conn: sqlite3.Connection,
    *,
    name: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Run ledger, newest first, optionally for one job or status."""
    require_jobs_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if name is not None:
        clauses.append("j.name = ? COLLATE NOCASE")
        params.append(_clean_name(name))
    if status is not None:
        clauses.append("r.status = ?")
        params.append(require_choice(status, RUN_STATUSES, field="status"))
    rows = fetch_all(
        conn,
        f"{_RUN_SELECT} {where_clause(clauses)} ORDER BY r.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present_run(row) for row in rows]
