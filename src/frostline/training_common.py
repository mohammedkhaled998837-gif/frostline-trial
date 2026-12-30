"""Shared vocabulary and lookups for the training domain.

Course, session, and competency services all need the same
constants, date arithmetic, and row lookups; they live here once so
``training`` and ``training_sessions`` can both use them without an
import cycle.
"""

from __future__ import annotations

import sqlite3
from calendar import monthrange
from collections.abc import Sequence
from datetime import date
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date
from frostline.validation import require_code, require_text

Connection = sqlite3.Connection
Record = dict[str, Any]

CATEGORIES = ("safety", "equipment", "food_safety", "quality", "compliance", "other")
COURSE_STATUSES = ("active", "retired")
SESSION_STATUSES = ("scheduled", "completed", "cancelled")
ENROLMENT_STATUSES = ("enrolled", "attended", "absent", "cancelled")
ASSESSMENTS = ("pass", "fail")
MAX_ROLES_PER_COURSE = 50
EXPIRING_SOON_DAYS = 30


def add_months(day: date, months: int) -> date:
    """``day`` shifted by whole months, clamping to the month end."""
    index = (day.year * 12 + day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def expiry_for(achieved_on: date, validity_months: int) -> str:
    """Expiry date for an achievement; empty when it never expires."""
    if validity_months == 0:
        return ""
    return format_date(add_months(achieved_on, validity_months))


def normalize_role(value: object, *, field: str = "role") -> str:
    """Canonical role text: trimmed and lower-cased for matching."""
    return require_text(value, field=field, max_length=80).lower()  # type: ignore[arg-type]


def clean_roles(roles: Sequence[str]) -> list[str]:
    if isinstance(roles, (str, bytes)) or not isinstance(roles, Sequence):
        raise ValidationError(f"required roles must be a list of role names, got {roles!r}")
    cleaned = sorted({normalize_role(role, field="required role") for role in roles})
    if len(cleaned) > MAX_ROLES_PER_COURSE:
        raise ValidationError(f"a course can require at most {MAX_ROLES_PER_COURSE} roles")
    return cleaned


def course_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch a course row by code or raise."""
    normalized = require_code(code, field="course code")
    row = conn.execute("SELECT * FROM training_courses WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("training course", normalized)
    return row  # type: ignore[no-any-return]


def course_roles(conn: Connection, course_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT role FROM training_course_roles WHERE course_id = ? ORDER BY role",
        (course_id,),
    ).fetchall()
    return [str(row["role"]) for row in rows]


def course_dict(conn: Connection, row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["assessment_required"] = bool(record["assessment_required"])
    record["required_roles"] = course_roles(conn, int(row["id"]))
    return record


def worker_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch a labour worker row by code or raise."""
    normalized = require_code(code, field="worker code")
    row = conn.execute("SELECT * FROM labour_workers WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("worker", normalized)
    return row  # type: ignore[no-any-return]
