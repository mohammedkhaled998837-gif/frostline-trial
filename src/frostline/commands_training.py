"""CLI group: training (courses, sessions, competency records).

Examples:
    frostline training course add FLT-01 "Forklift refresher" \\
        --category equipment --validity-months 36 --duration-minutes 240 \\
        --role driver --role picker
    frostline training session schedule FLT-01 --on 2026-02-10 \\
        --trainer "A. Rahman" --capacity 8 --location "Training room"
    frostline training session enrol TRN-2026-0001 W-101
    frostline training session mark TRN-2026-0001 W-101 \\
        --attended --assessment pass --score 88
    frostline training session complete TRN-2026-0001
    frostline training competency record W-102 FLT-01 \\
        --achieved 2025-11-20 --certificate EXT-4417
    frostline training report compliance
    frostline training report expiry --within-days 60
    frostline training report hours --from 2026-01-01 --to 2026-03-31

Completing a session mints competency records for attended passes;
a course with ``--no-assessment`` certifies on attendance alone.
Validity zero means a competency never expires.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import training, training_reports
from frostline.command_common import (
    emit_result,
    group,
    leaf,
    list_handler,
    report_handler,
    result_handler,
)

COURSE_COLUMNS = [
    "code",
    "title",
    "category",
    "validity_months",
    "duration_minutes",
    "assessment_required",
    "status",
    "required_roles",
]
COMPETENCY_COLUMNS = [
    "worker_code",
    "course_code",
    "achieved_on",
    "expires_on",
    "status",
    "days_left",
    "source",
    "certificate_ref",
]
COMPLIANCE_COLUMNS = [
    "worker_code",
    "role",
    "course_code",
    "status",
    "achieved_on",
    "expires_on",
    "days_left",
]
EXPIRY_COLUMNS = [
    "worker_code",
    "role",
    "course_code",
    "expires_on",
    "days_left",
    "status",
]
HOURS_COLUMNS = [
    "worker_code",
    "worker_name",
    "attendances",
    "passes",
    "fails",
    "total_minutes",
    "total_hours",
]


def _course_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        training.create_course(
            args.conn,
            code=args.code,
            title=args.title,
            category=args.category,
            validity_months=args.validity_months,
            duration_minutes=args.duration_minutes,
            assessment_required=not args.no_assessment,
            required_roles=args.role or [],
            description=args.description,
            actor=args.actor,
        ),
    )


_course_list = list_handler(
    training.list_courses, COURSE_COLUMNS, [("status", "status"), ("search", "search")]
)
_course_show = result_handler(training.get_course, positional=("code",), actor=False)
_course_retire = result_handler(training.retire_course, positional=("code",))


def _course_roles(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        training.set_course_roles(
            args.conn, args.code, required_roles=args.role or [], actor=args.actor
        ),
    )


_competency_record = result_handler(
    training.record_competency,
    [
        ("worker_code", "worker"),
        ("course_code", "course"),
        ("achieved_on", "achieved"),
        ("expires_on", "expires"),
        ("certificate_ref", "certificate"),
        ("note", "note"),
    ],
)
_competency_list = list_handler(
    training.list_competencies,
    COMPETENCY_COLUMNS,
    [("as_of", "as_of")],
    positional=("worker",),
)
_report_compliance = report_handler(
    training_reports.compliance_matrix,
    COMPLIANCE_COLUMNS,
    rows_key="rows",
    filters=[("as_of", "as_of"), ("role", "role")],
)
_report_expiry = report_handler(
    training_reports.expiry_alerts,
    EXPIRY_COLUMNS,
    rows_key="alerts",
    filters=[("within_days", "within_days"), ("as_of", "as_of")],
)
_report_hours = report_handler(
    training_reports.training_hours,
    HOURS_COLUMNS,
    rows_key="workers",
    filters=[("period_start", "period_from"), ("period_end", "period_to")],
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "training", "training courses, sessions, and competencies")
    _register_courses(leaves)
    _register_sessions(leaves)
    _register_competencies(leaves)
    report = group(leaves, "report", "compliance, expiry, and hours reports")
    compliance = leaf(report, "compliance", "required-course cover per worker", _report_compliance)
    compliance.add_argument("--as-of", help="report date, YYYY-MM-DD (default today)")
    compliance.add_argument("--role", help="only workers in this role")
    expiry = leaf(report, "expiry", "competencies expired or expiring soon", _report_expiry)
    expiry.add_argument("--as-of", help="report date, YYYY-MM-DD (default today)")
    expiry.add_argument("--within-days", type=int, default=30)
    hours = leaf(report, "hours", "attended training time in a period", _report_hours)
    hours.add_argument("--from", dest="period_from", required=True, help="period start YYYY-MM-DD")
    hours.add_argument("--to", dest="period_to", required=True, help="period end YYYY-MM-DD")


# The session handlers live in training_cli_sessions (size seam);
# re-exported here so callers see one training command module.
# This import must come before the registration import below,
# which reads the session handlers from this module.
from frostline.training_cli_sessions import ENROLMENT_COLUMNS as ENROLMENT_COLUMNS  # noqa: E402, I001, PLC0414
from frostline.training_cli_sessions import SESSION_COLUMNS as SESSION_COLUMNS  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_cancel as _session_cancel  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_complete as _session_complete  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_document as _session_document  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_enrol as _session_enrol  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_list as _session_list  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_mark as _session_mark  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_schedule as _session_schedule  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_show as _session_show  # noqa: E402, PLC0414
from frostline.training_cli_sessions import _session_unenrol as _session_unenrol  # noqa: E402, PLC0414

from frostline.training_cli_register import (  # noqa: E402
    _register_competencies,
    _register_courses,
    _register_sessions,
)
