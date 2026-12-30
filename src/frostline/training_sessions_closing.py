"""Training session closing: completion and cancellation.

Split from ``training_sessions`` (scheduling and listing sessions),
which re-exports these names so existing callers are unchanged.
Completing a session mints competency records for attended passes
(or every attended worker, where the course needs no assessment);
cancelling closes the session and all its live enrolments.
"""

from __future__ import annotations

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.timeutil import format_date, now_ts, today_utc
from frostline.training_common import Connection, Record, course_row, expiry_for
from frostline.training_schema import require_training_schema
from frostline.training_sessions import _scheduled_session, session_dict, session_row
from frostline.validation import require_date, require_text

__all__ = [
    "cancel_session",
    "complete_session",
]

_audit = audit.entity_recorder("training_session", "training.session")


def complete_session(
    conn: Connection,
    number: str,
    *,
    completed_on: str | None = None,
    actor: str | None = None,
) -> Record:
    """Close a session and mint competencies for attended passes.

    Every live enrolment must be marked first; where the course
    requires an assessment, every attended worker must have a
    result. Absent and failed workers earn nothing.
    """
    require_training_schema(conn)
    with db_module.transaction(conn):
        session = _scheduled_session(conn, number)
        course = course_row(conn, str(session["course_code"]))
        if completed_on is None:
            day = require_date(str(session["scheduled_on"]), field="session date")
        else:
            day = require_date(completed_on, field="completed on")
        if format_date(day) < str(session["scheduled_on"]):
            raise ValidationError(
                f"completed on {format_date(day)} is before the session date "
                f"{session['scheduled_on']}"
            )
        if day > today_utc():
            raise ValidationError(f"completed on {format_date(day)} is in the future")
        enrolments = conn.execute(
            "SELECT e.*, w.code AS worker_code FROM training_enrolments e "
            "JOIN labour_workers w ON w.id = e.worker_id WHERE e.session_id = ? "
            "AND e.status <> 'cancelled' ORDER BY w.code",
            (int(session["id"]),),
        ).fetchall()
        unmarked = [str(row["worker_code"]) for row in enrolments if row["status"] == "enrolled"]
        if unmarked:
            raise StateError(
                "session cannot complete with unmarked enrolments: " + ", ".join(unmarked)
            )
        if course["assessment_required"]:
            unassessed = [
                str(row["worker_code"])
                for row in enrolments
                if row["status"] == "attended" and not row["assessment"]
            ]
            if unassessed:
                raise StateError(
                    "session cannot complete without assessment results for: "
                    + ", ".join(unassessed)
                )
        expires = expiry_for(day, int(course["validity_months"]))
        minted: list[str] = []
        for row in enrolments:
            earned = row["status"] == "attended" and (
                not course["assessment_required"] or row["assessment"] == "pass"
            )
            if not earned:
                continue
            conn.execute(
                "INSERT INTO training_competencies (worker_id, course_id, achieved_on, "
                "expires_on, source, session_id, recorded_at) VALUES (?, ?, ?, ?, "
                "'session', ?, ?) ON CONFLICT (worker_id, course_id, achieved_on) "
                "DO UPDATE SET expires_on = excluded.expires_on, source = 'session', "
                "session_id = excluded.session_id, certificate_ref = '', note = '', "
                "recorded_at = excluded.recorded_at",
                (
                    int(row["worker_id"]),
                    int(course["id"]),
                    format_date(day),
                    expires,
                    int(session["id"]),
                    now_ts(),
                ),
            )
            minted.append(str(row["worker_code"]))
        conn.execute(
            "UPDATE training_sessions SET status = 'completed', completed_on = ?, "
            "updated_at = ? WHERE id = ?",
            (format_date(day), now_ts(), int(session["id"])),
        )
        _audit(
            conn,
            actor,
            "complete",
            str(session["number"]),
            {"competent": minted, "completed_on": format_date(day)},
        )
        result = session_dict(conn, session_row(conn, str(session["number"])), with_enrolments=True)
        result["competent_workers"] = minted
        return result


def cancel_session(
    conn: Connection, number: str, *, reason: str, actor: str | None = None
) -> Record:
    """Cancel a scheduled session and all its live enrolments."""
    require_training_schema(conn)
    clean_reason = require_text(reason, field="reason", max_length=300)
    with db_module.transaction(conn):
        session = _scheduled_session(conn, number)
        conn.execute(
            "UPDATE training_enrolments SET status = 'cancelled', assessment = '', "
            "score_percent = NULL, marked_at = ? WHERE session_id = ? "
            "AND status <> 'cancelled'",
            (now_ts(), int(session["id"])),
        )
        conn.execute(
            "UPDATE training_sessions SET status = 'cancelled', cancelled_reason = ?, "
            "updated_at = ? WHERE id = ?",
            (clean_reason, now_ts(), int(session["id"])),
        )
        _audit(conn, actor, "cancel", str(session["number"]), {"reason": clean_reason})
        return session_dict(conn, session_row(conn, str(session["number"])), with_enrolments=True)
