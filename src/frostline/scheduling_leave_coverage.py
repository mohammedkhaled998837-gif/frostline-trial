"""CLI coverage leaves: required headcount against the roster.

Split from :mod:`frostline.scheduling_cli_leave` (which re-exports
these names); registered under the same ``scheduling`` group.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import scheduling_reports
from frostline.command_common import (
    emit_result,
    group,
    leaf,
    list_handler,
    report_handler,
    result_handler,
)
from frostline.errors import ValidationError
from frostline.scheduling_reports import REQUIREMENT_STATUSES, WEEKDAY_NAMES


def parse_clock(text: str, *, field: str) -> int:
    """Parse ``HH:MM`` into minutes after midnight, typed on failure."""
    parts = text.strip().split(":")
    if (
        len(parts) != 2
        or not 1 <= len(parts[0]) <= 2
        or not 1 <= len(parts[1]) <= 2
        or not parts[0].isascii()
        or not parts[1].isascii()
        or not parts[0].isdigit()
        or not parts[1].isdigit()
    ):
        raise ValidationError(f"{field} must be a time like 06:00, got {text!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValidationError(f"{field} must be a time like 06:00, got {text!r}")
    return hour * 60 + minute


REQUIREMENT_COLUMNS = [
    "weekday_name",
    "start_minute",
    "role",
    "required_headcount",
    "status",
]
COVERAGE_COLUMNS = [
    "date",
    "weekday_name",
    "start_minute",
    "role",
    "required_headcount",
    "scheduled_headcount",
    "shortfall",
    "surplus",
]


def _coverage_set(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        scheduling_reports.set_coverage_requirement(
            args.conn,
            weekday=args.weekday,
            start_minute=parse_clock(args.start, field="start"),
            required_headcount=args.required,
            role=args.role,
            active=not args.inactive,
            actor=args.actor,
        ),
    )


_coverage_list = list_handler(
    scheduling_reports.list_coverage_requirements,
    REQUIREMENT_COLUMNS,
    [("status", "status"), ("limit", "limit")],
)
_coverage_report = report_handler(
    scheduling_reports.coverage_report,
    COVERAGE_COLUMNS,
    rows_key="rows",
    filters=[
        ("period_start", "period_from"),
        ("period_end", "period_to"),
        ("only_shortfalls", "only_shortfalls"),
    ],
)
_coverage_conflicts = result_handler(scheduling_reports.pending_conflicts_report, actor=False)


def register_coverage(leaves: Any) -> None:
    coverage = group(leaves, "coverage", "required headcount against the roster")
    set_req = leaf(coverage, "set", "set a coverage requirement", _coverage_set)
    set_req.add_argument("--weekday", choices=WEEKDAY_NAMES, required=True)
    set_req.add_argument("--start", required=True, help="shift start HH:MM UTC")
    set_req.add_argument("--required", type=int, required=True, help="required headcount")
    set_req.add_argument("--role", default="", help="empty means any role counts")
    set_req.add_argument("--inactive", action="store_true")
    listing = leaf(coverage, "list", "list coverage requirements", _coverage_list)
    listing.add_argument("--status", choices=REQUIREMENT_STATUSES)
    listing.add_argument("--limit", type=int, default=500)
    report = leaf(coverage, "report", "coverage against requirements", _coverage_report)
    report.add_argument("--from", dest="period_from", required=True)
    report.add_argument("--to", dest="period_to", required=True)
    report.add_argument("--only-shortfalls", action="store_true")
    leaf(coverage, "conflicts", "pending requests clashing with the roster", _coverage_conflicts)
