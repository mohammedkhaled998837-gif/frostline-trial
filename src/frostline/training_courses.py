"""Training course definitions and their mandatory roles.

Split from ``training``: that module is the one face callers see,
while the course lifecycle -- define a course and the roles it is
mandatory for, list and inspect courses, replace a course's
roles, and retire it once no sessions remain scheduled -- lives
here. ``training`` re-exports these names, so existing imports
keep working. Sessions live in ``training_sessions`` and
competency records in ``training_competencies``.
"""

from __future__ import annotations

from collections.abc import Sequence

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.training_common import (
    CATEGORIES,
    COURSE_STATUSES,
    Connection,
    Record,
    clean_roles,
    course_dict,
    course_row,
)
from frostline.training_schema import require_training_schema
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
    status_search_clauses,
    where_suffix,
)

_audit_course = audit.entity_recorder("training_course", "training.course")


def create_course(
    conn: Connection,
    *,
    code: str,
    title: str,
    category: str = "other",
    validity_months: int = 12,
    duration_minutes: int = 60,
    assessment_required: bool = True,
    required_roles: Sequence[str] = (),
    description: str = "",
    actor: str | None = None,
) -> Record:
    """Define a course and the roles it is mandatory for."""
    require_training_schema(conn)
    normalized = require_code(code, field="course code")
    clean_title = require_text(title, field="title", max_length=200)
    clean_category = require_choice(category, CATEGORIES, field="category")
    validity = require_int_range(validity_months, field="validity months", minimum=0, maximum=120)
    duration = require_int_range(
        duration_minutes, field="duration minutes", minimum=1, maximum=10080
    )
    if not isinstance(assessment_required, bool):
        raise ValidationError(
            f"assessment_required must be true or false, got {assessment_required!r}"
        )
    roles = clean_roles(required_roles)
    clean_description = optional_text(description, field="description")
    stamp = now_ts()
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM training_courses WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"training course {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO training_courses (code, title, category, validity_months, "
            "duration_minutes, assessment_required, status, description, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                normalized,
                clean_title,
                clean_category,
                validity,
                duration,
                int(assessment_required),
                clean_description,
                stamp,
                stamp,
            ),
        )
        course_id = int(cursor.lastrowid or 0)
        for role in roles:
            conn.execute(
                "INSERT INTO training_course_roles (course_id, role) VALUES (?, ?)",
                (course_id, role),
            )
        _audit_course(
            conn, actor, "create", normalized, {"category": clean_category, "required_roles": roles}
        )
        return course_dict(conn, course_row(conn, normalized))


def get_course(conn: Connection, code: str) -> Record:
    require_training_schema(conn)
    return course_dict(conn, course_row(conn, code))


def list_courses(
    conn: Connection,
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[Record]:
    require_training_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=COURSE_STATUSES,
        field="course status",
        search=search,
        search_columns=("code", "title"),
    )
    rows = conn.execute(
        f"SELECT * FROM training_courses{where_suffix(clauses)} ORDER BY code LIMIT ?",  # noqa: S608
        (*params, capped_limit(limit)),
    ).fetchall()
    return [course_dict(conn, row) for row in rows]


def retire_course(conn: Connection, code: str, *, actor: str | None = None) -> Record:
    """Retire a course: no new sessions, out of the compliance matrix."""
    require_training_schema(conn)
    with db_module.transaction(conn):
        row = course_row(conn, code)
        if row["status"] == "retired":
            raise StateError(f"training course {row['code']} is already retired")
        open_sessions = conn.execute(
            "SELECT COUNT(*) AS n FROM training_sessions "
            "WHERE course_id = ? AND status = 'scheduled'",
            (int(row["id"]),),
        ).fetchone()
        if int(open_sessions["n"]) > 0:
            raise StateError(
                f"training course {row['code']} still has scheduled sessions; "
                "complete or cancel them before retiring it"
            )
        conn.execute(
            "UPDATE training_courses SET status = 'retired', updated_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit_course(conn, actor, "retire", str(row["code"]))
        return course_dict(conn, course_row(conn, str(row["code"])))


def set_course_roles(
    conn: Connection,
    code: str,
    *,
    required_roles: Sequence[str],
    actor: str | None = None,
) -> Record:
    """Replace the roles a course is mandatory for."""
    require_training_schema(conn)
    roles = clean_roles(required_roles)
    with db_module.transaction(conn):
        row = course_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"training course {row['code']} is retired; its roles are frozen")
        conn.execute("DELETE FROM training_course_roles WHERE course_id = ?", (int(row["id"]),))
        for role in roles:
            conn.execute(
                "INSERT INTO training_course_roles (course_id, role) VALUES (?, ?)",
                (int(row["id"]), role),
            )
        conn.execute(
            "UPDATE training_courses SET updated_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit_course(conn, actor, "roles", str(row["code"]), {"required_roles": roles})
        return course_dict(conn, course_row(conn, str(row["code"])))
