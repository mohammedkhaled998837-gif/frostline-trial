"""Training compliance matrix: required-course cover, cell by cell.

The matrix answers the auditor's question: for every active
worker, is every course mandatory for their role current? Each
cell is ``current``, ``expiring_soon`` (inside the warning
window), ``expired``, or ``missing`` (never achieved), judged from
the latest competency record on or before the as-of date. Courses
with no required roles are optional and never appear; retired
courses and workers who have left are excluded.

Split from :mod:`frostline.training_reports` at the size seam;
that module re-exports these names so existing imports are
unchanged. The as-of and latest-record helpers live here because
the expiry alerts there judge the same records.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from frostline.timeutil import format_date, today_utc
from frostline.training_common import (
    EXPIRING_SOON_DAYS,
    Connection,
    Record,
    course_roles,
    normalize_role,
)
from frostline.training_schema import require_training_schema
from frostline.validation import require_date

__all__ = ["compliance_matrix"]

CELL_STATUSES = ("current", "expiring_soon", "expired", "missing")


def _as_of(as_of: str | None) -> date:
    return today_utc() if as_of is None else require_date(as_of, field="as of")


def _latest_records(conn: Connection, as_of: date) -> dict[tuple[int, int], dict[str, Any]]:
    """Latest competency per (worker, course) achieved by ``as_of``."""
    rows = conn.execute(
        "SELECT t.worker_id, t.course_id, t.achieved_on, t.expires_on, t.source "
        "FROM training_competencies t WHERE t.achieved_on <= ? "
        "ORDER BY t.achieved_on, t.id",
        (format_date(as_of),),
    ).fetchall()
    latest: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        latest[(int(row["worker_id"]), int(row["course_id"]))] = {
            "achieved_on": str(row["achieved_on"]),
            "expires_on": str(row["expires_on"]),
            "source": str(row["source"]),
        }
    return latest


def _cell_status(record: dict[str, Any] | None, as_of: date) -> tuple[str, int | None]:
    if record is None:
        return "missing", None
    expires = str(record["expires_on"])
    if not expires:
        return "current", None
    days_left = (require_date(expires, field="expiry date") - as_of).days
    if days_left < 0:
        return "expired", days_left
    if days_left <= EXPIRING_SOON_DAYS:
        return "expiring_soon", days_left
    return "current", days_left


def compliance_matrix(
    conn: Connection, *, as_of: str | None = None, role: str | None = None
) -> Record:
    """Required-course cover for every active worker, cell by cell."""
    require_training_schema(conn)
    day = _as_of(as_of)
    role_filter = None if role is None else normalize_role(role)
    courses = conn.execute(
        "SELECT * FROM training_courses WHERE status = 'active' ORDER BY code"
    ).fetchall()
    required: list[tuple[Any, list[str]]] = []
    for course in courses:
        roles = course_roles(conn, int(course["id"]))
        if roles:
            required.append((course, roles))
    workers = conn.execute(
        "SELECT * FROM labour_workers WHERE status = 'active' ORDER BY code"
    ).fetchall()
    latest = _latest_records(conn, day)
    rows: list[Record] = []
    counts = dict.fromkeys(CELL_STATUSES, 0)
    for worker in workers:
        worker_role = str(worker["role"]).strip().lower()
        if role_filter is not None and worker_role != role_filter:
            continue
        for course, roles in required:
            if worker_role not in roles:
                continue
            record = latest.get((int(worker["id"]), int(course["id"])))
            status, days_left = _cell_status(record, day)
            counts[status] += 1
            rows.append(
                {
                    "worker_code": str(worker["code"]),
                    "worker_name": str(worker["name"]),
                    "role": worker_role,
                    "course_code": str(course["code"]),
                    "course_title": str(course["title"]),
                    "status": status,
                    "achieved_on": "" if record is None else record["achieved_on"],
                    "expires_on": "" if record is None else record["expires_on"],
                    "days_left": days_left,
                }
            )
    total = sum(counts.values())
    covered = counts["current"] + counts["expiring_soon"]
    return {
        "as_of": format_date(day),
        "role": role_filter or "",
        "rows": rows,
        "counts": counts,
        "total_cells": total,
        "compliance_bp": None if total == 0 else covered * 10000 // total,
    }
