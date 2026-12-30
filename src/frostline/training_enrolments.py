"""Training enrolments: booking, cancellation, and attendance marking.

Split from ``training_sessions`` (scheduling, listing, completion,
and cancellation of sessions), which re-exports these names so
existing callers are unchanged. An enrolment is one worker booked
onto a session; marking records attendance and, where the course
requires it, the assessment result that completion later judges.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.training_common import ASSESSMENTS, Connection, Record, worker_row
from frostline.training_schema import require_training_schema
from frostline.training_sessions import _scheduled_session, session_dict, session_row
from frostline.validation import require_choice, require_int_range

__all__ = [
    "cancel_enrolment",
    "enrol_worker",
    "mark_attendance",
]

_audit = audit.entity_recorder("training_session", "training.session")


def enrol_worker(
    conn: Connection, number: str, worker_code: str, *, actor: str | None = None
) -> Record:
    """Book an active worker onto a scheduled session, seats permitting."""
    require_training_schema(conn)
    with db_module.transaction(conn):
        session = _scheduled_session(conn, number)
        worker = worker_row(conn, worker_code)
        if worker["status"] != "active":
            raise StateError(f"worker {worker['code']} is {worker['status']}, not active")
        existing = conn.execute(
            "SELECT * FROM training_enrolments WHERE session_id = ? AND worker_id = ?",
            (int(session["id"]), int(worker["id"])),
        ).fetchone()
        if existing is not None and existing["status"] != "cancelled":
            raise ConflictError(
                f"worker {worker['code']} is already enrolled on session {session['number']}"
            )
        taken = conn.execute(
            "SELECT COUNT(*) AS n FROM training_enrolments WHERE session_id = ? "
            "AND status IN ('enrolled', 'attended', 'absent')",
            (int(session["id"]),),
        ).fetchone()
        if int(taken["n"]) >= int(session["capacity"]):
            raise ConflictError(
                f"training session {session['number']} is full ({session['capacity']} seats)"
            )
        if existing is not None:
            conn.execute(
                "UPDATE training_enrolments SET status = 'enrolled', assessment = '', "
                "score_percent = NULL, enrolled_at = ?, marked_at = '' WHERE id = ?",
                (now_ts(), int(existing["id"])),
            )
        else:
            conn.execute(
                "INSERT INTO training_enrolments (session_id, worker_id, status, enrolled_at) "
                "VALUES (?, ?, 'enrolled', ?)",
                (int(session["id"]), int(worker["id"]), now_ts()),
            )
        _audit(conn, actor, "enrol", str(session["number"]), {"worker": str(worker["code"])})
        return session_dict(conn, session_row(conn, str(session["number"])), with_enrolments=True)


def _enrolment_row(conn: Connection, session_id: int, worker_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM training_enrolments WHERE session_id = ? AND worker_id = ?",
        (session_id, worker_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("enrolment", f"session {session_id} worker {worker_id}")
    return row  # type: ignore[no-any-return]


def _active_enrolment(
    conn: Connection, number: str, worker_code: str
) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
    """Scheduled session, worker, and their live enrolment, or typed refusal."""
    session = _scheduled_session(conn, number)
    worker = worker_row(conn, worker_code)
    enrolment = _enrolment_row(conn, int(session["id"]), int(worker["id"]))
    if enrolment["status"] == "cancelled":
        raise StateError(f"worker {worker['code']} is not enrolled on session {session['number']}")
    return session, worker, enrolment


def cancel_enrolment(
    conn: Connection, number: str, worker_code: str, *, actor: str | None = None
) -> Record:
    """Take a worker off a scheduled session, freeing the seat."""
    require_training_schema(conn)
    with db_module.transaction(conn):
        session, worker, enrolment = _active_enrolment(conn, number, worker_code)
        conn.execute(
            "UPDATE training_enrolments SET status = 'cancelled', assessment = '', "
            "score_percent = NULL, marked_at = ? WHERE id = ?",
            (now_ts(), int(enrolment["id"])),
        )
        _audit(conn, actor, "unenrol", str(session["number"]), {"worker": str(worker["code"])})
        return session_dict(conn, session_row(conn, str(session["number"])), with_enrolments=True)


def mark_attendance(
    conn: Connection,
    number: str,
    worker_code: str,
    *,
    attended: bool,
    assessment: str | None = None,
    score_percent: int | None = None,
    actor: str | None = None,
) -> Record:
    """Mark one enrolment attended/absent, with its assessment result."""
    require_training_schema(conn)
    if not isinstance(attended, bool):
        raise ValidationError(f"attended must be true or false, got {attended!r}")
    clean_assessment = ""
    if assessment is not None:
        clean_assessment = require_choice(assessment, ASSESSMENTS, field="assessment")
    score: int | None = None
    if score_percent is not None:
        score = require_int_range(score_percent, field="score percent", minimum=0, maximum=100)
    if not attended and (clean_assessment or score is not None):
        raise ValidationError("an absent worker cannot have an assessment result")
    with db_module.transaction(conn):
        session, worker, enrolment = _active_enrolment(conn, number, worker_code)
        if (clean_assessment or score is not None) and not session["course_assessment_required"]:
            raise ValidationError(f"course {session['course_code']} does not require an assessment")
        conn.execute(
            "UPDATE training_enrolments SET status = ?, assessment = ?, "
            "score_percent = ?, marked_at = ? WHERE id = ?",
            (
                "attended" if attended else "absent",
                clean_assessment,
                score,
                now_ts(),
                int(enrolment["id"]),
            ),
        )
        _audit(
            conn,
            actor,
            "mark",
            str(session["number"]),
            {
                "worker": str(worker["code"]),
                "attended": attended,
                "assessment": clean_assessment,
            },
        )
        return session_dict(conn, session_row(conn, str(session["number"])), with_enrolments=True)
