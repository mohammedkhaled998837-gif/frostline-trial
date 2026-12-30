"""Competency records: external certificates and current standing.

Split out of :mod:`frostline.training` (which owns courses and
re-exports the sessions) to keep both files focused. The competency
functions are re-exported from ``training``, so callers may import
them from either module. A competency expires ``validity_months``
after it was achieved (zero validity never expires); renewals are
new records, and the latest achievement per worker and course is
the current one.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, today_utc
from frostline.training_common import (
    EXPIRING_SOON_DAYS,
    Connection,
    Record,
    course_row,
    expiry_for,
    worker_row,
)
from frostline.training_schema import require_training_schema
from frostline.validation import optional_text, require_date

_audit_competency = audit.entity_recorder("training_competency", "training.competency")


def competency_dict(row: sqlite3.Row, *, as_of: date) -> Record:
    record = row_to_dict(row)
    expires = str(record.get("expires_on") or "")
    if not expires:
        record["status"] = "current"
        record["days_left"] = None
    else:
        left = (require_date(expires, field="expiry date") - as_of).days
        record["days_left"] = left
        if left < 0:
            record["status"] = "expired"
        elif left <= EXPIRING_SOON_DAYS:
            record["status"] = "expiring_soon"
        else:
            record["status"] = "current"
    return record


def record_competency(
    conn: Connection,
    *,
    worker_code: str,
    course_code: str,
    achieved_on: str,
    expires_on: str | None = None,
    certificate_ref: str = "",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Record an external certificate or prior achievement by hand."""
    require_training_schema(conn)
    achieved = require_date(achieved_on, field="achieved on")
    if achieved > today_utc():
        raise ValidationError(f"achieved on {format_date(achieved)} is in the future")
    clean_ref = optional_text(certificate_ref, field="certificate reference", max_length=120)
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        worker = worker_row(conn, worker_code)
        course = course_row(conn, course_code)
        if course["status"] != "active":
            raise StateError(
                f"training course {course['code']} is retired; "
                "new competencies cannot be recorded against it"
            )
        if expires_on is None:
            expires = expiry_for(achieved, int(course["validity_months"]))
        else:
            expiry_day = require_date(expires_on, field="expires on")
            if expiry_day <= achieved:
                raise ValidationError(
                    f"expires on {format_date(expiry_day)} must be after "
                    f"achieved on {format_date(achieved)}"
                )
            expires = format_date(expiry_day)
        existing = conn.execute(
            "SELECT id FROM training_competencies WHERE worker_id = ? AND course_id = ? "
            "AND achieved_on = ?",
            (int(worker["id"]), int(course["id"]), format_date(achieved)),
        ).fetchone()
        if existing is not None:
            raise ConflictError(
                f"worker {worker['code']} already has a {course['code']} competency "
                f"achieved on {format_date(achieved)}"
            )
        cursor = conn.execute(
            "INSERT INTO training_competencies (worker_id, course_id, achieved_on, "
            "expires_on, source, certificate_ref, note, recorded_at) "
            "VALUES (?, ?, ?, ?, 'manual', ?, ?, ?)",
            (
                int(worker["id"]),
                int(course["id"]),
                format_date(achieved),
                expires,
                clean_ref,
                clean_note,
                now_ts(),
            ),
        )
        _audit_competency(
            conn,
            actor,
            "record",
            str(cursor.lastrowid or 0),
            {
                "worker": str(worker["code"]),
                "course": str(course["code"]),
                "achieved_on": format_date(achieved),
                "expires_on": expires,
            },
        )
        row = conn.execute(
            "SELECT t.*, w.code AS worker_code, c.code AS course_code "
            "FROM training_competencies t JOIN labour_workers w ON w.id = t.worker_id "
            "JOIN training_courses c ON c.id = t.course_id WHERE t.id = ?",
            (int(cursor.lastrowid or 0),),
        ).fetchone()
        return competency_dict(row, as_of=today_utc())


def latest_competency(
    conn: Connection, worker_id: int, course_id: int, *, as_of: date
) -> Record | None:
    """The current record for a worker/course pair as of a date."""
    row = conn.execute(
        "SELECT t.*, w.code AS worker_code, c.code AS course_code "
        "FROM training_competencies t JOIN labour_workers w ON w.id = t.worker_id "
        "JOIN training_courses c ON c.id = t.course_id "
        "WHERE t.worker_id = ? AND t.course_id = ? AND t.achieved_on <= ? "
        "ORDER BY t.achieved_on DESC, t.id DESC LIMIT 1",
        (worker_id, course_id, format_date(as_of)),
    ).fetchone()
    if row is None:
        return None
    return competency_dict(row, as_of=as_of)


def list_competencies(
    conn: Connection, worker_code: str, *, as_of: str | None = None
) -> list[Record]:
    """Latest competency per course for one worker, with status."""
    require_training_schema(conn)
    day = today_utc() if as_of is None else require_date(as_of, field="as of")
    worker = worker_row(conn, worker_code)
    courses = conn.execute(
        "SELECT DISTINCT course_id FROM training_competencies WHERE worker_id = ?",
        (int(worker["id"]),),
    ).fetchall()
    records: list[Record] = []
    for item in courses:
        record = latest_competency(conn, int(worker["id"]), int(item["course_id"]), as_of=day)
        if record is not None:
            records.append(record)
    records.sort(key=lambda record: str(record["course_code"]))
    return records
