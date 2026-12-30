"""Training sessions: scheduling, listing, completion, cancellation.

A session is one scheduled run of a course. Workers enrol up to
capacity, attendance and assessment results are marked per
enrolment (that register lives in ``training_enrolments`` and is
re-exported here), and completing the session mints competency
records for attended passes (or every attended worker, where the
course needs no assessment). Completion refuses while any live
enrolment is unmarked or unassessed, so nobody is certified by a
half-finished register. Completion and cancellation live in
``training_sessions_closing`` and are re-exported here.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.errors import NotFoundError, StateError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts
from frostline.training_common import (
    SESSION_STATUSES,
    Connection,
    Record,
    course_row,
)
from frostline.training_schema import require_training_schema
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_date,
    require_int_range,
    where_suffix,
)

__all__ = [
    "cancel_enrolment",
    "cancel_session",
    "complete_session",
    "enrol_worker",
    "get_session",
    "list_sessions",
    "mark_attendance",
    "schedule_session",
    "session_dict",
    "session_row",
]

_audit = audit.entity_recorder("training_session", "training.session")

_SESSION_SELECT = (
    "SELECT s.*, c.code AS course_code, c.title AS course_title, "
    "c.assessment_required AS course_assessment_required "
    "FROM training_sessions s JOIN training_courses c ON c.id = s.course_id "
)


def session_row(conn: Connection, number: str) -> sqlite3.Row:
    """Fetch a session row (with course fields) by number or raise."""
    normalized = require_code(number, field="session number")
    row = conn.execute(_SESSION_SELECT + "WHERE s.number = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("training session", normalized)
    return row  # type: ignore[no-any-return]


def session_dict(conn: Connection, row: sqlite3.Row, *, with_enrolments: bool = False) -> Record:
    record = row_to_dict(row)
    record["course_assessment_required"] = bool(record["course_assessment_required"])
    counts = conn.execute(
        "SELECT status, COUNT(*) AS n FROM training_enrolments "
        "WHERE session_id = ? GROUP BY status",
        (int(row["id"]),),
    ).fetchall()
    by_status = {str(item["status"]): int(item["n"]) for item in counts}
    record["enrolled_count"] = sum(
        by_status.get(status, 0) for status in ("enrolled", "attended", "absent")
    )
    record["attended_count"] = by_status.get("attended", 0)
    record["seats_left"] = int(row["capacity"]) - record["enrolled_count"]
    if with_enrolments:
        rows = conn.execute(
            "SELECT e.*, w.code AS worker_code, w.name AS worker_name, w.role AS worker_role "
            "FROM training_enrolments e JOIN labour_workers w ON w.id = e.worker_id "
            "WHERE e.session_id = ? ORDER BY w.code",
            (int(row["id"]),),
        ).fetchall()
        record["enrolments"] = [row_to_dict(item) for item in rows]
    return record


def schedule_session(
    conn: Connection,
    *,
    course_code: str,
    scheduled_on: str,
    trainer: str = "",
    location: str = "",
    capacity: int = 12,
    actor: str | None = None,
) -> Record:
    """Schedule one run of an active course."""
    require_training_schema(conn)
    day = require_date(scheduled_on, field="session date")
    seats = require_int_range(capacity, field="capacity", minimum=1, maximum=1000)
    clean_trainer = optional_text(trainer, field="trainer", max_length=120)
    clean_location = optional_text(location, field="location", max_length=120)
    stamp = now_ts()
    with db_module.transaction(conn):
        course = course_row(conn, course_code)
        if course["status"] != "active":
            raise StateError(f"training course {course['code']} is retired")
        number = next_document_number(conn, prefix="TRN", table="training_sessions")
        conn.execute(
            "INSERT INTO training_sessions (number, course_id, scheduled_on, trainer, "
            "location, capacity, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
            (
                number,
                int(course["id"]),
                format_date(day),
                clean_trainer,
                clean_location,
                seats,
                stamp,
                stamp,
            ),
        )
        _audit(
            conn,
            actor,
            "schedule",
            number,
            {"course": str(course["code"]), "scheduled_on": format_date(day)},
        )
        return session_dict(conn, session_row(conn, number))


def get_session(conn: Connection, number: str) -> Record:
    require_training_schema(conn)
    return session_dict(conn, session_row(conn, number), with_enrolments=True)


def list_sessions(
    conn: Connection,
    *,
    status: str | None = None,
    course_code: str | None = None,
    limit: int = 200,
) -> list[Record]:
    require_training_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("s.status = ?")
        params.append(require_choice(status, SESSION_STATUSES, field="session status"))
    if course_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(course_code, field="course code"))
    rows = conn.execute(
        _SESSION_SELECT + where_suffix(clauses) + " ORDER BY s.scheduled_on, s.number LIMIT ?",
        (*params, capped_limit(limit)),
    ).fetchall()
    return [session_dict(conn, row) for row in rows]


def _scheduled_session(conn: Connection, number: str) -> sqlite3.Row:
    row = session_row(conn, number)
    if row["status"] != "scheduled":
        raise StateError(f"training session {row['number']} is {row['status']}")
    return row


# Enrolment and attendance marking live in training_enrolments, and
# completion and cancellation live in training_sessions_closing
# (both split for size); re-exported here so callers see one
# sessions module. The imports sit at the bottom because both
# modules read the session helpers above from this module.
from frostline.training_enrolments import (  # noqa: E402
    cancel_enrolment,
    enrol_worker,
    mark_attendance,
)
from frostline.training_sessions_closing import (  # noqa: E402
    cancel_session,
    complete_session,
)
