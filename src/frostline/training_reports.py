"""Training expiry and hours reports.

The compliance matrix lives in
:mod:`frostline.training_compliance` and is re-exported here so
existing imports are unchanged.

Expiry alerts list the latest record per worker and course that is
already expired or expires inside a window, soonest first, so
refresher sessions can be scheduled before cover lapses.

Training hours count attended enrolments in completed sessions
inside a period, at the course's stated duration. Manual
certificates carry no hours here: nobody sat in a room for them.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from frostline.timeutil import format_date
from frostline.training_common import Connection, Record
from frostline.training_schema import require_training_schema
from frostline.validation import require_date, require_int_range, require_period

__all__ = ["compliance_matrix", "expiry_alerts", "training_hours"]


def expiry_alerts(conn: Connection, *, within_days: int = 30, as_of: str | None = None) -> Record:
    """Expired and soon-to-expire competencies, most urgent first."""
    require_training_schema(conn)
    day = _as_of(as_of)
    window = require_int_range(within_days, field="within days", minimum=0, maximum=3650)
    try:
        horizon = day + timedelta(days=window)
    except OverflowError:
        horizon = date.max
    workers = {
        int(row["id"]): row
        for row in conn.execute("SELECT * FROM labour_workers WHERE status = 'active'").fetchall()
    }
    courses = {
        int(row["id"]): row
        for row in conn.execute("SELECT * FROM training_courses WHERE status = 'active'").fetchall()
    }
    alerts: list[Record] = []
    for (worker_id, course_id), record in _latest_records(conn, day).items():
        if worker_id not in workers or course_id not in courses:
            continue
        expires = str(record["expires_on"])
        if not expires:
            continue
        expiry_day = require_date(expires, field="expiry date")
        if expiry_day > horizon:
            continue
        days_left = (expiry_day - day).days
        alerts.append(
            {
                "worker_code": str(workers[worker_id]["code"]),
                "worker_name": str(workers[worker_id]["name"]),
                "role": str(workers[worker_id]["role"]).strip().lower(),
                "course_code": str(courses[course_id]["code"]),
                "achieved_on": record["achieved_on"],
                "expires_on": expires,
                "days_left": days_left,
                "status": "expired" if days_left < 0 else "expiring_soon",
            }
        )
    alerts.sort(key=lambda item: (int(item["days_left"]), item["worker_code"], item["course_code"]))
    return {
        "as_of": format_date(day),
        "within_days": window,
        "alerts": alerts,
        "expired_count": sum(1 for item in alerts if item["status"] == "expired"),
        "expiring_count": sum(1 for item in alerts if item["status"] == "expiring_soon"),
    }


def _hours(minutes: int) -> float:
    return float((Decimal(minutes) / Decimal(60)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def training_hours(conn: Connection, *, period_start: str, period_end: str) -> Record:
    """Attended training time in completed sessions inside a period."""
    require_training_schema(conn)
    start, end = require_period(period_start, period_end, max_days=3660, max_label="training")
    rows = conn.execute(
        "SELECT w.code AS worker_code, w.name AS worker_name, c.code AS course_code, "
        "c.duration_minutes, e.assessment, COUNT(*) AS attendances "
        "FROM training_enrolments e "
        "JOIN training_sessions s ON s.id = e.session_id "
        "JOIN training_courses c ON c.id = s.course_id "
        "JOIN labour_workers w ON w.id = e.worker_id "
        "WHERE e.status = 'attended' AND s.status = 'completed' "
        "AND s.completed_on BETWEEN ? AND ? "
        "GROUP BY w.code, c.code, e.assessment ORDER BY w.code, c.code",
        (format_date(start), format_date(end)),
    ).fetchall()
    by_worker: dict[str, Record] = {}
    by_course: dict[str, Record] = {}
    for row in rows:
        minutes = int(row["duration_minutes"]) * int(row["attendances"])
        worker = by_worker.setdefault(
            str(row["worker_code"]),
            {
                "worker_code": str(row["worker_code"]),
                "worker_name": str(row["worker_name"]),
                "attendances": 0,
                "passes": 0,
                "fails": 0,
                "total_minutes": 0,
            },
        )
        course = by_course.setdefault(
            str(row["course_code"]),
            {
                "course_code": str(row["course_code"]),
                "attendances": 0,
                "passes": 0,
                "fails": 0,
                "total_minutes": 0,
            },
        )
        for bucket in (worker, course):
            bucket["attendances"] += int(row["attendances"])
            bucket["total_minutes"] += minutes
            if row["assessment"] == "pass":
                bucket["passes"] += int(row["attendances"])
            elif row["assessment"] == "fail":
                bucket["fails"] += int(row["attendances"])
    worker_rows = sorted(by_worker.values(), key=lambda item: str(item["worker_code"]))
    course_rows = sorted(by_course.values(), key=lambda item: str(item["course_code"]))
    for bucket in (*worker_rows, *course_rows):
        bucket["total_hours"] = _hours(int(bucket["total_minutes"]))
    total_minutes = sum(int(item["total_minutes"]) for item in worker_rows)
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "workers": worker_rows,
        "courses": course_rows,
        "total_minutes": total_minutes,
        "total_hours": _hours(total_minutes),
        "total_attendances": sum(int(item["attendances"]) for item in worker_rows),
    }


# The compliance matrix lives in training_compliance (split for
# size); re-exported here so existing imports keep working.
# expiry_alerts above reads _as_of and _latest_records back from
# this namespace at call time, so this import must stay.
from frostline.training_compliance import (  # noqa: E402, I001
    CELL_STATUSES as CELL_STATUSES,  # noqa: PLC0414
    _as_of as _as_of,  # noqa: PLC0414
    _cell_status as _cell_status,  # noqa: PLC0414
    _latest_records as _latest_records,  # noqa: PLC0414
    compliance_matrix,
)
