"""Training courses and competency records.

The flow an operator follows: define a course (and the roles it is
mandatory for), schedule a session, enrol workers up to capacity,
mark attendance and assessment results, then complete the session.
Courses live in ``training_courses`` and are re-exported here;
sessions live in ``training_sessions`` and are re-exported here;
completion is the only moment competency records are minted from a
session. External certificates are recorded directly with
:func:`record_competency`; competency records live in
``training_competencies`` and are re-exported here.

A competency expires ``validity_months`` after it was achieved
(zero validity never expires). Renewals are new records; the
latest achievement per worker and course is the current one, and
the reports in ``training_reports`` judge compliance from that.
"""

from __future__ import annotations

from frostline.training_common import (
    ASSESSMENTS,
    CATEGORIES,
    COURSE_STATUSES,
    ENROLMENT_STATUSES,
    EXPIRING_SOON_DAYS,
    SESSION_STATUSES,
    add_months,
    course_dict,
    course_roles,
    course_row,
    expiry_for,
    normalize_role,
    worker_row,
)
from frostline.training_sessions import (
    cancel_enrolment,
    cancel_session,
    complete_session,
    enrol_worker,
    get_session,
    list_sessions,
    mark_attendance,
    schedule_session,
    session_dict,
    session_row,
)

__all__ = [
    "ASSESSMENTS",
    "CATEGORIES",
    "COURSE_STATUSES",
    "ENROLMENT_STATUSES",
    "EXPIRING_SOON_DAYS",
    "SESSION_STATUSES",
    "add_months",
    "cancel_enrolment",
    "cancel_session",
    "competency_dict",
    "complete_session",
    "course_dict",
    "course_roles",
    "course_row",
    "create_course",
    "enrol_worker",
    "expiry_for",
    "get_course",
    "get_session",
    "latest_competency",
    "list_competencies",
    "list_courses",
    "list_sessions",
    "mark_attendance",
    "normalize_role",
    "record_competency",
    "retire_course",
    "schedule_session",
    "session_dict",
    "session_row",
    "set_course_roles",
    "worker_row",
]

# Competency records live in ``training_competencies`` (split for
# size); re-exported here so callers see one training module.
from frostline.training_competencies import (  # noqa: F401
    _audit_competency,
    competency_dict,
    latest_competency,
    list_competencies,
    record_competency,
)

# Courses live in ``training_courses`` (split for size);
# re-exported here so callers see one training module.
from frostline.training_courses import (  # noqa: F401
    _audit_course,
    create_course,
    get_course,
    list_courses,
    retire_course,
    set_course_roles,
)
