"""CLI group: scheduled report subscriptions.

Examples:
    frostline report-subscriptions create "morning occupancy" \\
        --report occupancy --cadence daily \\
        --recipient ops@example.com --send-time 06:00
    frostline report-subscriptions create "weekly compliance" \\
        --report compliance --cadence weekly --weekday monday \\
        --format csv --recipient qa@example.com
    frostline report-subscriptions create "month-end valuation" \\
        --report valuation --cadence monthly --day-of-month 1 \\
        --recipient finance@example.com
    frostline report-subscriptions due
    frostline report-subscriptions mark-run 1 --note "sent to ops"
    frostline report-subscriptions runs --subscription 1
    frostline report-subscriptions pause 1
    frostline report-subscriptions resume 1

Frostline schedules and ledgers; it does not send mail. An
operator script polls ``due``, produces each report with the
``report`` commands, sends it, and calls ``mark-run`` so the
ledger records the period covered. Times are UTC, like every
timestamp Frostline stores.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import report_subscriptions
from frostline.command_common import emit_result, group, leaf, list_handler
from frostline.errors import ValidationError

_SUBSCRIPTION_COLUMNS = [
    "id",
    "name",
    "report_kind",
    "cadence",
    "send_time",
    "format",
    "status",
    "next_due_at",
    "last_run_at",
]
_DUE_COLUMNS = [
    "id",
    "name",
    "report_kind",
    "cadence",
    "format",
    "next_due_at",
    "period_start",
    "period_end",
    "overdue",
]
_RUN_COLUMNS = [
    "id",
    "subscription_name",
    "period_start",
    "period_end",
    "format",
    "ran_at",
    "ran_by",
    "note",
]
_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _weekday(value: str | None) -> int | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if cleaned in _WEEKDAYS:
        return _WEEKDAYS[cleaned]
    if cleaned.isascii() and cleaned.isdigit() and len(cleaned) == 1:
        return int(cleaned)
    raise ValidationError(f"weekday must be monday..sunday or 0-6 (0=Monday), got {value!r}")


def _create(args: argparse.Namespace) -> int:
    result = report_subscriptions.create_subscription(
        args.conn,
        name=args.name,
        report_kind=args.report,
        cadence=args.cadence,
        recipients=tuple(args.recipient or ()),
        format=args.format,
        weekday=_weekday(args.weekday),
        day_of_month=args.day_of_month,
        send_time=args.send_time,
        start_on=args.start_on,
        at=args.at,
        actor=args.actor,
    )
    return emit_result(args, result)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "report-subscriptions", "scheduled report subscriptions")
    create = leaf(leaves, "create", "register a report subscription", _create)
    create.add_argument("name")
    create.add_argument("--report", required=True, choices=list(report_subscriptions.REPORT_KINDS))
    create.add_argument("--cadence", required=True, choices=list(report_subscriptions.CADENCES))
    create.add_argument(
        "--recipient",
        action="append",
        required=True,
        help="recipient email address, repeatable",
    )
    create.add_argument("--format", default="json", choices=list(report_subscriptions.FORMATS))
    create.add_argument("--weekday", help="weekly cadence: monday..sunday or 0-6")
    create.add_argument("--day-of-month", type=int, help="monthly cadence: 1-31, clamped")
    create.add_argument("--send-time", default="06:00", help="UTC HH:MM (default 06:00)")
    create.add_argument("--start-on", help="earliest due date YYYY-MM-DD")
    create.add_argument("--at", help="creation moment, UTC ISO (default: now)")
    list_leaf = leaf(
        leaves,
        "list",
        "list subscriptions",
        list_handler(
            report_subscriptions.list_subscriptions,
            _SUBSCRIPTION_COLUMNS,
            filters=(
                ("status", "status"),
                ("report_kind", "report"),
                ("cadence", "cadence"),
                ("limit", "limit"),
                ("offset", "offset"),
            ),
        ),
    )
    list_leaf.add_argument("--status", choices=list(report_subscriptions.SUBSCRIPTION_STATUSES))
    list_leaf.add_argument("--report", choices=list(report_subscriptions.REPORT_KINDS))
    list_leaf.add_argument("--cadence", choices=list(report_subscriptions.CADENCES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(
        leaves,
        "show",
        "show one subscription",
        lambda args: emit_result(args, report_subscriptions.get_subscription(args.conn, args.id)),
    )
    show.add_argument("id", type=int)
    for name, help_text, fn in (
        (
            "pause",
            "pause scheduling (missed periods are skipped)",
            report_subscriptions.pause_subscription,
        ),
        ("resume", "resume scheduling from now", report_subscriptions.resume_subscription),
    ):
        action = leaf(
            leaves,
            name,
            help_text,
            lambda args, fn=fn: emit_result(
                args, fn(args.conn, args.id, at=args.at, actor=args.actor)
            ),
        )
        action.add_argument("id", type=int)
        action.add_argument("--at", help="moment, UTC ISO (default: now)")
    due = leaf(
        leaves,
        "due",
        "subscriptions due now, with the period each run covers",
        list_handler(
            report_subscriptions.due_subscriptions,
            _DUE_COLUMNS,
            filters=(("at", "at"), ("limit", "limit")),
        ),
    )
    due.add_argument("--at", help="evaluate as of this moment, UTC ISO (default: now)")
    due.add_argument("--limit", type=int, default=200)
    mark = leaf(
        leaves,
        "mark-run",
        "ledger a completed run and advance the schedule",
        lambda args: emit_result(
            args,
            report_subscriptions.mark_run(
                args.conn, args.id, at=args.at, note=args.note, actor=args.actor
            ),
        ),
    )
    mark.add_argument("id", type=int)
    mark.add_argument("--at", help="run moment, UTC ISO (default: now)")
    mark.add_argument("--note", default="", help="note recorded in the run ledger")
    runs = leaf(
        leaves,
        "runs",
        "run ledger, newest first",
        list_handler(
            report_subscriptions.list_runs,
            _RUN_COLUMNS,
            filters=(
                ("subscription_id", "subscription"),
                ("limit", "limit"),
                ("offset", "offset"),
            ),
        ),
    )
    runs.add_argument("--subscription", type=int)
    runs.add_argument("--limit", type=int, default=200)
    runs.add_argument("--offset", type=int, default=0)
