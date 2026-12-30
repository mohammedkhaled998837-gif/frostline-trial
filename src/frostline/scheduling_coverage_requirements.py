"""Coverage requirements: how many scheduled workers one shift needs.

Split from :mod:`frostline.scheduling_reports` (which owns the
coverage report) so each module stays reviewable;
``scheduling_reports`` re-exports these names so callers see one
scheduling reports module.

A coverage requirement states how many scheduled workers one shift
needs: a weekday (Monday is 0), a shift start minute, and a role —
empty role meaning any worker counts. Requirements are set, not
accumulated: setting the same weekday/start/role again replaces the
headcount, and setting zero (or deactivating) retires the need
without erasing that it was once required.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text, require_int_range
from frostline.validation_filters import require_choice, where_clause
from frostline.validation_query import capped_limit

REQUIREMENT_STATUSES = ("active", "inactive")
WEEKDAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
MAX_HEADCOUNT = 1000

_audit_coverage = audit.entity_recorder("scheduling_coverage_requirement", "scheduling.coverage")


def _requirement_record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "role": row["role"],
        "weekday": int(row["weekday"]),
        "weekday_name": WEEKDAY_NAMES[int(row["weekday"])],
        "start_minute": int(row["start_minute"]),
        "required_headcount": int(row["required_headcount"]),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _clean_weekday(value: object) -> int:
    if isinstance(value, str):
        name = require_choice(value, WEEKDAY_NAMES, field="weekday")
        return WEEKDAY_NAMES.index(name)
    return require_int_range(value, field="weekday", minimum=0, maximum=6)  # type: ignore[arg-type]


def set_coverage_requirement(
    conn: sqlite3.Connection,
    *,
    weekday: int | str,
    start_minute: int,
    required_headcount: int,
    role: str = "",
    active: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Set (or replace) the headcount one weekly shift needs."""
    require_scheduling_schema(conn)
    clean_weekday = _clean_weekday(weekday)
    start = require_int_range(start_minute, field="start minute", minimum=0, maximum=1439)
    headcount = require_int_range(
        required_headcount, field="required headcount", minimum=0, maximum=MAX_HEADCOUNT
    )
    clean_role = optional_text(role, field="role", max_length=80)
    if not isinstance(active, bool):
        raise ValidationError(f"active must be true or false, got {active!r}")
    with db_module.transaction(conn):
        stamp = now_ts()
        conn.execute(
            "INSERT INTO scheduling_coverage_requirements (role, weekday, start_minute, "
            "required_headcount, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (role, weekday, start_minute) DO UPDATE SET "
            "required_headcount = excluded.required_headcount, "
            "status = excluded.status, updated_at = excluded.updated_at",
            (
                clean_role,
                clean_weekday,
                start,
                headcount,
                "active" if active else "inactive",
                stamp,
                stamp,
            ),
        )
        row = conn.execute(
            "SELECT * FROM scheduling_coverage_requirements "
            "WHERE role = ? AND weekday = ? AND start_minute = ?",
            (clean_role, clean_weekday, start),
        ).fetchone()
        _audit_coverage(
            conn,
            actor_name(actor),
            "requirement",
            int(row["id"]),
            {
                "role": clean_role,
                "weekday": clean_weekday,
                "start_minute": start,
                "required_headcount": headcount,
            },
        )
        return _requirement_record(row)


def list_coverage_requirements(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    require_scheduling_schema(conn)
    capped = capped_limit(limit, maximum=2000)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, REQUIREMENT_STATUSES, field="status"))
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM scheduling_coverage_requirements {where} "  # noqa: S608
        "ORDER BY weekday, start_minute, role LIMIT ?",
        params,
    ).fetchall()
    return [_requirement_record(row) for row in rows]
