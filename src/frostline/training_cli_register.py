"""CLI registration for the training group leaves.

Split from :mod:`frostline.commands_training` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import training
from frostline.command_common import group, leaf
from frostline.commands_training import (
    _competency_list,
    _competency_record,
    _course_add,
    _course_list,
    _course_retire,
    _course_roles,
    _course_show,
    _session_cancel,
    _session_complete,
    _session_enrol,
    _session_list,
    _session_mark,
    _session_schedule,
    _session_show,
    _session_unenrol,
)


def _register_courses(leaves: Any) -> None:
    sub = group(leaves, "course", "course catalogue")
    add = leaf(sub, "add", "define a course", _course_add)
    add.add_argument("code", help="course code, unique estate-wide")
    add.add_argument("title")
    add.add_argument("--category", choices=training.CATEGORIES, default="other")
    add.add_argument(
        "--validity-months",
        type=int,
        default=12,
        help="months a pass stays valid; 0 never expires",
    )
    add.add_argument("--duration-minutes", type=int, default=60)
    add.add_argument(
        "--no-assessment",
        action="store_true",
        help="attendance alone certifies; no pass/fail needed",
    )
    add.add_argument(
        "--role",
        action="append",
        metavar="ROLE",
        help="worker role this course is mandatory for; repeatable",
    )
    add.add_argument("--description", default="")
    listing = leaf(sub, "list", "list courses", _course_list)
    listing.add_argument("--status", choices=training.COURSE_STATUSES)
    listing.add_argument("--search", help="match code or title text")
    show = leaf(sub, "show", "show one course", _course_show)
    show.add_argument("code")
    retire = leaf(sub, "retire", "retire a course", _course_retire)
    retire.add_argument("code")
    roles = leaf(sub, "roles", "replace the roles a course is mandatory for", _course_roles)
    roles.add_argument("code")
    roles.add_argument(
        "--role",
        action="append",
        metavar="ROLE",
        help="required role; repeatable, omit all to make the course optional",
    )


def _register_sessions(leaves: Any) -> None:
    sub = group(leaves, "session", "scheduled course runs")
    schedule = leaf(sub, "schedule", "schedule a session", _session_schedule)
    schedule.add_argument("course")
    schedule.add_argument("--on", required=True, help="session date YYYY-MM-DD")
    schedule.add_argument("--trainer", default="")
    schedule.add_argument("--location", default="")
    schedule.add_argument("--capacity", type=int, default=12)
    listing = leaf(sub, "list", "list sessions", _session_list)
    listing.add_argument("--status", choices=training.SESSION_STATUSES)
    listing.add_argument("--course", help="only sessions of this course code")
    show = leaf(sub, "show", "show one session and its enrolments", _session_show)
    show.add_argument("number")
    enrol = leaf(sub, "enrol", "book a worker onto a session", _session_enrol)
    enrol.add_argument("number")
    enrol.add_argument("worker")
    unenrol = leaf(sub, "unenrol", "take a worker off a session", _session_unenrol)
    unenrol.add_argument("number")
    unenrol.add_argument("worker")
    mark = leaf(sub, "mark", "mark attendance and assessment", _session_mark)
    mark.add_argument("number")
    mark.add_argument("worker")
    attendance = mark.add_mutually_exclusive_group(required=True)
    attendance.add_argument("--attended", action="store_true", help="worker attended")
    attendance.add_argument("--absent", action="store_false", dest="attended", help="worker absent")
    mark.add_argument("--assessment", choices=training.ASSESSMENTS)
    mark.add_argument("--score", type=int, help="assessment score percent 0-100")
    complete = leaf(sub, "complete", "complete a session and mint competencies", _session_complete)
    complete.add_argument("number")
    complete.add_argument("--on", help="completion date YYYY-MM-DD (default session date)")
    cancel = leaf(sub, "cancel", "cancel a scheduled session", _session_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", required=True)


def _register_competencies(leaves: Any) -> None:
    sub = group(leaves, "competency", "competency records")
    record = leaf(sub, "record", "record an external certificate", _competency_record)
    record.add_argument("worker")
    record.add_argument("course")
    record.add_argument("--achieved", required=True, help="achievement date YYYY-MM-DD")
    record.add_argument("--expires", help="expiry date YYYY-MM-DD (default from course validity)")
    record.add_argument("--certificate", default="", help="external certificate reference")
    record.add_argument("--note", default="")
    listing = leaf(sub, "list", "latest competency per course for a worker", _competency_list)
    listing.add_argument("worker")
    listing.add_argument("--as-of", help="status date, YYYY-MM-DD (default today)")
