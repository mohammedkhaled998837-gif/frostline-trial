"""CLI handlers for training sessions (split).

Split from :mod:`frostline.commands_training` for size;
re-exported there so registration reads the session handlers
from one training command module.
"""

from __future__ import annotations

from typing import Any

from frostline import training
from frostline.command_common import document_handler, list_handler, result_handler

SESSION_COLUMNS = [
    "number",
    "course_code",
    "scheduled_on",
    "trainer",
    "location",
    "capacity",
    "enrolled_count",
    "seats_left",
    "status",
]
ENROLMENT_COLUMNS = [
    "worker_code",
    "worker_name",
    "worker_role",
    "status",
    "assessment",
    "score_percent",
]


def _session_document(service_fn: Any, fields: Any = (), **kwargs: Any) -> Any:
    """Document handler for a session record with its enrolments."""
    return document_handler(
        service_fn,
        fields,
        exclude=("enrolments",),
        sections=(("Enrolments", "enrolments", ENROLMENT_COLUMNS),),
        **kwargs,
    )


_session_schedule = result_handler(
    training.schedule_session,
    [
        ("course_code", "course"),
        ("scheduled_on", "on"),
        ("trainer", "trainer"),
        ("location", "location"),
        ("capacity", "capacity"),
    ],
)
_session_list = list_handler(
    training.list_sessions, SESSION_COLUMNS, [("status", "status"), ("course_code", "course")]
)
_session_show = _session_document(training.get_session, positional=("number",))
_session_enrol = _session_document(
    training.enrol_worker, positional=("number", "worker"), actor=True
)
_session_unenrol = _session_document(
    training.cancel_enrolment, positional=("number", "worker"), actor=True
)
_session_mark = _session_document(
    training.mark_attendance,
    [("attended", "attended"), ("assessment", "assessment"), ("score_percent", "score")],
    positional=("number", "worker"),
    actor=True,
)
_session_complete = _session_document(
    training.complete_session,
    [("completed_on", "on")],
    positional=("number",),
    actor=True,
)
_session_cancel = _session_document(
    training.cancel_session, [("reason", "reason")], positional=("number",), actor=True
)
