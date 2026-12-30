"""Report handlers for the ``labour`` group.

Split from :mod:`frostline.commands_labour` (which owns the worker,
shift, and task leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import labour_reports
from frostline.command_scaffold import emit_document


def _report_cost(args: argparse.Namespace) -> int:
    report = labour_reports.labour_cost(args.conn, since=args.since, until=args.until)
    return emit_document(
        args,
        report,
        exclude=("workers",),
        sections=(
            (
                "Workers",
                "workers",
                ["worker_code", "shifts", "paid_minutes", "overtime_minutes", "pay"],
            ),
        ),
    )


def _report_throughput(args: argparse.Namespace) -> int:
    report = labour_reports.task_throughput(args.conn, since=args.since, until=args.until)
    columns = [
        "key",
        "tasks",
        "planned_minutes",
        "actual_minutes",
        "variance_minutes",
        "actual_vs_planned_bps",
    ]
    return emit_document(
        args,
        report,
        exclude=("by_worker", "by_kind"),
        sections=(
            ("By worker", "by_worker", columns),
            ("By kind", "by_kind", columns),
        ),
    )


def _report_aging(args: argparse.Namespace) -> int:
    report = labour_reports.unassigned_aging(args.conn, as_of=args.as_of or "")
    return emit_document(
        args,
        report,
        exclude=("tasks", "buckets"),
        sections=(
            (
                "Open unassigned tasks",
                "tasks",
                ["id", "number", "kind", "title", "priority", "age_minutes"],
            ),
        ),
    )
