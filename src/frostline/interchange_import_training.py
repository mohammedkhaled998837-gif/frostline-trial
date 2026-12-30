"""Training handlers for snapshot import (format version 13).

Courses are keyed by code, required roles by course and role,
sessions by number, enrolments by session and worker, and
competency records by worker, course, and achievement date. A
retired course and a completed or cancelled session are
terminal: an identical re-import converges, any rewrite is
refused, and new roles, sessions, or enrolments cannot land
under a pre-existing terminal parent. Completion is re-judged,
never trusted: a completed session's live enrolments are all
marked (and assessed where the course requires it), its seats
were never oversold, and every session-sourced competency
matches the pass that minted it, expiry included.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _date,
    _existing_id,
    _existing_row,
    _field_upsert,
    _flag,
    _guard_child,
    _int,
    _opt_date,
    _opt_int,
    _optional_code,
    _parent_row,
    _resolve,
    _terminal_stamped_upsert,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.interchange_import_training_coherence import validate_training_coherence
from frostline.training_common import (
    ASSESSMENTS,
    CATEGORIES,
    COURSE_STATUSES,
    ENROLMENT_STATUSES,
    MAX_ROLES_PER_COURSE,
    SESSION_STATUSES,
    normalize_role,
)
from frostline.validation import optional_text, require_choice, require_code, require_text

__all__ = ["validate_training_coherence"]

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

COMPETENCY_SOURCES = ("session", "manual")


def _course_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    code = require_code(_text(row, "course_code"), field="course code")
    return _parent_row(imp.conn, "training_courses", "code", code, "training course")


def _session_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "session_number"), field="session number")
    return _parent_row(imp.conn, "training_sessions", "number", number, "training session")


def _worker_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    code = require_code(_text(row, "worker_code"), field="worker code")
    return _parent_row(imp.conn, "labour_workers", "code", code, "worker")


def import_training_courses(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "title",
        "category",
        "validity_months",
        "duration_minutes",
        "assessment_required",
        "status",
        "description",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="course code")
        validity = _int(row, "validity_months", default=12)
        if not 0 <= validity <= 120:
            raise ValidationError("validity months must be 0 to 120")
        duration = _int(row, "duration_minutes", default=60)
        if not 1 <= duration <= 10080:
            raise ValidationError("duration minutes must be 1 to 10080")
        values = (
            require_text(_text(row, "title"), field="title", max_length=200),
            require_choice(_text(row, "category", default="other"), CATEGORIES, field="category"),
            validity,
            duration,
            _flag(row, "assessment_required"),
            require_choice(_text(row, "status", default="active"), COURSE_STATUSES, field="status"),
            optional_text(_text(row, "description"), field="description"),
        )
        existing_row = _existing_row(imp.conn, "training_courses", "code", code)
        _terminal_stamped_upsert(
            imp,
            "training_courses",
            code,
            existing_row,
            row=row,
            table="training_courses",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            prefix_values=(code,),
            label=f"training course {code}",
            terminal_statuses=("retired",),
            include_updated_at=True,
        )

    imp._each("training_courses", rows, handle)


def import_training_course_roles(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        course = _course_parent(imp, row)
        role = normalize_role(_text(row, "role"), field="required role")
        existing_row = imp.conn.execute(
            "SELECT course_id AS id, role FROM training_course_roles "
            "WHERE course_id = ? AND role = ?",
            (int(course["id"]), role),
        ).fetchone()
        _guard_child(
            imp,
            parent_entity="training_courses",
            parent_key=str(course["code"]),
            parent_status=str(course["status"]),
            terminal_statuses=("retired",),
            label=f"training course {course['code']} is retired",
            existing_row=existing_row,
            fields=("role",),
            incoming=(role,),
        )
        if existing_row is None:
            count = imp.conn.execute(
                "SELECT COUNT(*) AS n FROM training_course_roles WHERE course_id = ?",
                (int(course["id"]),),
            ).fetchone()
            if int(count["n"]) >= MAX_ROLES_PER_COURSE:
                raise ValidationError(f"a course can require at most {MAX_ROLES_PER_COURSE} roles")
            imp.conn.execute(
                "INSERT INTO training_course_roles (course_id, role) VALUES (?, ?)",
                (int(course["id"]), role),
            )
            imp.counts["training_course_roles"]["created"] += 1
            imp.created_keys.add(("training_course_roles", f"{course['code']}/{role}"))
        elif imp.conflict("training_course_roles", f"{course['code']}/{role}") == "update":
            imp.counts["training_course_roles"]["updated"] += 1

    imp._each("training_course_roles", rows, handle)


def import_training_sessions(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "course_id",
        "scheduled_on",
        "trainer",
        "location",
        "capacity",
        "status",
        "completed_on",
        "cancelled_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="session number")
        course = _course_parent(imp, row)
        status = require_choice(
            _text(row, "status", default="scheduled"), SESSION_STATUSES, field="status"
        )
        scheduled_on = _date(row, "scheduled_on")
        completed_on = _opt_date(row, "completed_on")
        cancelled_reason = optional_text(
            _text(row, "cancelled_reason"), field="cancelled reason", max_length=300
        )
        _check_stamps(
            f"training session {number}",
            status,
            {"completed_on": completed_on, "cancelled_reason": cancelled_reason},
            {"completed_on": ("completed",), "cancelled_reason": ("cancelled",)},
        )
        if completed_on and completed_on < scheduled_on:
            raise ValidationError(f"training session {number} completed before its session date")
        capacity = _int(row, "capacity", default=12)
        if not 1 <= capacity <= 1000:
            raise ValidationError("capacity must be 1 to 1000")
        values = (
            int(course["id"]),
            scheduled_on,
            optional_text(_text(row, "trainer"), field="trainer", max_length=120),
            optional_text(_text(row, "location"), field="location", max_length=120),
            capacity,
            status,
            completed_on,
            cancelled_reason,
        )
        existing_row = _existing_row(imp.conn, "training_sessions", "number", number)
        if (
            existing_row is None
            and str(course["status"]) == "retired"
            and not imp.was_created("training_courses", str(course["code"]))
        ):
            raise StateError(
                f"training course {course['code']} is retired; "
                "new sessions cannot be scheduled on it"
            )
        numbered_upsert(
            imp,
            "training_sessions",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"training session {number}",
            terminal_statuses=("completed", "cancelled"),
        )

    imp._each("training_sessions", rows, handle)


def import_training_enrolments(imp: _Importer, rows: list[Any]) -> None:
    fields = ("status", "assessment", "score_percent", "enrolled_at", "marked_at")

    def handle(row: dict[str, Any]) -> None:
        session = _session_parent(imp, row)
        worker = _worker_parent(imp, row)
        status = require_choice(
            _text(row, "status", default="enrolled"), ENROLMENT_STATUSES, field="status"
        )
        assessment = _text(row, "assessment").strip().lower()
        if assessment:
            assessment = require_choice(assessment, ASSESSMENTS, field="assessment")
        score = _opt_int(row, "score_percent")
        if score is not None and not 0 <= score <= 100:
            raise ValidationError("score percent must be 0 to 100")
        if status != "attended" and (assessment or score is not None):
            raise ValidationError("only an attended enrolment carries an assessment result")
        if status == "cancelled" and (assessment or score is not None):
            raise ValidationError("a cancelled enrolment carries no assessment result")
        enrolled_at = _timestamp(row, "enrolled_at")
        marked_at = _text(row, "marked_at")
        marked = _timestamp(row, "marked_at") if marked_at else ""
        if status in ("attended", "absent", "cancelled") and not marked:
            raise ValidationError(f"a {status} enrolment carries a marked_at stamp")
        if status == "enrolled" and marked:
            raise ValidationError("an enrolled enrolment carries no marked_at stamp")
        values = (status, assessment, score, enrolled_at, marked)
        existing_row = imp.conn.execute(
            "SELECT * FROM training_enrolments WHERE session_id = ? AND worker_id = ?",
            (int(session["id"]), int(worker["id"])),
        ).fetchone()
        _guard_child(
            imp,
            parent_entity="training_sessions",
            parent_key=str(session["number"]),
            parent_status=str(session["status"]),
            terminal_statuses=("completed", "cancelled"),
            label=f"training session {session['number']} is {session['status']}",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        if (
            existing_row is None
            and str(session["status"]) == "scheduled"
            and str(worker["status"]) != "active"
            and not imp.was_created("labour_workers", str(worker["code"]))
        ):
            raise StateError(
                f"worker {worker['code']} is {worker['status']}, not active; "
                "they cannot enrol on a scheduled session"
            )
        _field_upsert(
            imp,
            "training_enrolments",
            f"{session['number']}/{worker['code']}",
            _existing_id(existing_row),
            table="training_enrolments",
            fields=fields,
            values=values,
            insert_prefix=("session_id", "worker_id"),
            insert_values=(int(session["id"]), int(worker["id"]), *values),
        )

    imp._each("training_enrolments", rows, handle)


def import_training_competencies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "expires_on",
        "source",
        "session_id",
        "certificate_ref",
        "note",
        "recorded_at",
    )

    def handle(row: dict[str, Any]) -> None:
        worker = _worker_parent(imp, row)
        course = _course_parent(imp, row)
        achieved_on = _date(row, "achieved_on")
        expires_on = _opt_date(row, "expires_on")
        if expires_on and expires_on <= achieved_on:
            raise ValidationError("expires on must be after achieved on")
        source = require_choice(
            _text(row, "source", default="manual"), COMPETENCY_SOURCES, field="source"
        )
        session_number = _optional_code(row, "session_number")
        if (source == "session") != bool(session_number):
            raise ValidationError(
                "a session-sourced competency names its session; a manual one does not"
            )
        session_id = (
            _resolve(
                imp.conn,
                "SELECT id FROM training_sessions WHERE number = ?",
                (session_number,),
                "training session",
                session_number,
            )
            if session_number
            else None
        )
        values = (
            expires_on,
            source,
            session_id,
            optional_text(
                _text(row, "certificate_ref"), field="certificate reference", max_length=120
            ),
            optional_text(_text(row, "note"), field="note"),
            _timestamp(row, "recorded_at"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM training_competencies WHERE worker_id = ? "
            "AND course_id = ? AND achieved_on = ?",
            (int(worker["id"]), int(course["id"]), achieved_on),
        ).fetchone()
        _field_upsert(
            imp,
            "training_competencies",
            f"{worker['code']}/{course['code']}@{achieved_on}",
            _existing_id(existing_row),
            table="training_competencies",
            fields=fields,
            values=values,
            insert_prefix=("worker_id", "course_id", "achieved_on"),
            insert_values=(int(worker["id"]), int(course["id"]), achieved_on, *values),
            before_update=lambda: _competency_history(values, existing_row, fields),
        )

    imp._each("training_competencies", rows, handle)


def _competency_history(
    values: tuple[Any, ...], existing_row: Any, fields: tuple[str, ...]
) -> None:
    if existing_row is not None and values != tuple(existing_row[field] for field in fields):
        raise StateError(
            "a competency record is recorded history; snapshot import cannot rewrite it"
        )
