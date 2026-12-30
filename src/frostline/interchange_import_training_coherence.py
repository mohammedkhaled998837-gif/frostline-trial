"""Training coherence checks for snapshot import (version 13).

Completion is re-judged, never trusted: a completed session's
live enrolments are all marked (and assessed where the course
requires it), its seats were never oversold, a retired course
has no scheduled sessions, and every session-sourced competency
matches the pass that minted it, expiry included. Only sessions
and competencies this import created are judged, so a document
that merely re-states history converges.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.interchange_import_common import _existing_row, _text
from frostline.timeutil import parse_date
from frostline.training_common import expiry_for
from frostline.validation import require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _session_problems(conn: Any, session: Any) -> list[str]:
    """Completion disagreements for one session."""
    course = conn.execute(
        "SELECT * FROM training_courses WHERE id = ?", (int(session["course_id"]),)
    ).fetchone()
    enrolments = conn.execute(
        "SELECT e.*, w.code AS worker_code FROM training_enrolments e "
        "JOIN labour_workers w ON w.id = e.worker_id WHERE e.session_id = ?",
        (int(session["id"]),),
    ).fetchall()
    problems: list[str] = []
    live = [row for row in enrolments if str(row["status"]) != "cancelled"]
    if len(live) > int(session["capacity"]):
        problems.append(f"{len(live)} live enrolments oversell {session['capacity']} seats")
    if str(session["status"]) == "completed":
        unmarked = [str(row["worker_code"]) for row in live if row["status"] == "enrolled"]
        if unmarked:
            problems.append("completed with unmarked enrolments: " + ", ".join(unmarked))
        if course is not None and int(course["assessment_required"]):
            unassessed = [
                str(row["worker_code"])
                for row in live
                if row["status"] == "attended" and not row["assessment"]
            ]
            if unassessed:
                problems.append(
                    "completed without assessment results for: " + ", ".join(unassessed)
                )
        if course is not None and not int(course["assessment_required"]):
            assessed = [str(row["worker_code"]) for row in live if row["assessment"]]
            if assessed:
                problems.append(
                    "assessment results on a course that requires none: " + ", ".join(assessed)
                )
    if str(session["status"]) == "cancelled":
        standing = [str(row["worker_code"]) for row in live]
        if standing:
            problems.append("cancelled with live enrolments standing: " + ", ".join(standing))
    if (
        course is not None
        and str(course["status"]) == "retired"
        and session["status"] == "scheduled"
    ):
        problems.append(f"scheduled on retired course {course['code']}")
    return problems


def validate_training_coherence(imp: _Importer, session_rows: list[Any]) -> None:
    """Re-judge completion for sessions this import touched.

    A completed session's live enrolments are all marked and,
    where the course requires an assessment, assessed; live
    enrolments never oversell the seats; a retired course has no
    scheduled sessions; and every session-sourced competency
    matches an attended pass (or attended worker) on its
    completed session, achieved and expiring as completion
    minted it.
    """
    numbers = {
        require_code(_text(row, "number"), field="session number")
        for row in session_rows
        if isinstance(row, dict) and _text(row, "number").strip()
    }
    numbers |= {
        key.split("/", 1)[0] for entity, key in imp.created_keys if entity == "training_enrolments"
    }
    for number in sorted(numbers):
        touched = imp.was_created("training_sessions", number) or any(
            imp.was_created("training_enrolments", key)
            for entity, key in imp.created_keys
            if entity == "training_enrolments" and key.startswith(f"{number}/")
        )
        session = _existing_row(imp.conn, "training_sessions", "number", number)
        if session is None or not touched:
            continue
        problems = _session_problems(imp.conn, session)
        for problem in problems:
            imp.errors.append(
                {
                    "entity": "training_sessions",
                    "key": number,
                    "error": f"training session {number}: {problem}",
                }
            )
    _validate_competency_sources(imp)


def _validate_competency_sources(imp: _Importer) -> None:
    """Session-sourced competencies must match their minting pass."""
    keys = {key for entity, key in imp.created_keys if entity == "training_competencies"}
    if not keys:
        return
    rows = imp.conn.execute(
        "SELECT t.*, w.code AS worker_code, c.code AS course_code, "
        "c.validity_months, c.assessment_required, "
        "s.number AS session_number, s.status AS session_status, "
        "s.completed_on, s.course_id AS session_course_id "
        "FROM training_competencies t "
        "JOIN labour_workers w ON w.id = t.worker_id "
        "JOIN training_courses c ON c.id = t.course_id "
        "LEFT JOIN training_sessions s ON s.id = t.session_id "
        "WHERE t.source = 'session'"
    ).fetchall()
    for row in rows:
        key = f"{row['worker_code']}/{row['course_code']}@{row['achieved_on']}"
        if key not in keys:
            continue
        problems: list[str] = []
        if str(row["session_status"]) != "completed":
            problems.append("names a session that never completed")
        if int(row["session_course_id"]) != int(row["course_id"]):
            problems.append("names a session of another course")
        if str(row["achieved_on"]) != str(row["completed_on"]):
            problems.append("was not achieved on the session's completion date")
        expected_expiry = expiry_for(
            parse_date(str(row["achieved_on"]), field="achieved on"),
            int(row["validity_months"]),
        )
        if str(row["expires_on"]) != expected_expiry:
            problems.append(
                f"expires {row['expires_on'] or 'never'}, not {expected_expiry or 'never'} "
                "as completion minted it"
            )
        enrolment = imp.conn.execute(
            "SELECT * FROM training_enrolments WHERE session_id = ? AND worker_id = ?",
            (int(row["session_id"]), int(row["worker_id"])),
        ).fetchone()
        earned = (
            enrolment is not None
            and str(enrolment["status"]) == "attended"
            and (not int(row["assessment_required"]) or str(enrolment["assessment"]) == "pass")
        )
        if not earned:
            problems.append("was not earned by an attended pass on that session")
        for problem in problems:
            imp.errors.append(
                {
                    "entity": "training_competencies",
                    "key": key,
                    "error": f"competency {key}: {problem}",
                }
            )
