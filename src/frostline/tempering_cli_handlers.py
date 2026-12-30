"""Leaf handlers and table columns for the tempering CLI group.

Split from :mod:`frostline.commands_tempering` (which owns argument
registration) so each module stays reviewable. The handlers and
columns are re-exported from ``commands_tempering`` so existing
imports are unchanged.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import tempering, tempering_billing, tempering_reports
from frostline.command_common import (
    bill_preview_handler,
    billed_handler,
    emit_document,
    emit_result,
    emit_rows,
    release_handler,
    unbilled_handler,
)
from frostline.errors import ValidationError
from frostline.inventory_lots import find_lot
from frostline.validation import parse_temp_milli, require_positive_int

_JOB_COLUMNS = [
    "number",
    "kind",
    "chamber_code",
    "customer_code",
    "status",
    "target_core",
    "total_units",
    "scheduled_start_at",
    "scheduled_end_at",
    "overdue",
]


def _temp_arg(text: str | None, milli: int | None, field: str) -> int:
    if (text is None) == (milli is None):
        raise ValidationError(f"give exactly one of --{field} or --{field}-milli")
    if text is not None:
        return parse_temp_milli(text, field=field)
    if milli is None:  # unreachable; keeps the type checker honest
        raise ValidationError(f"give exactly one of --{field} or --{field}-milli")
    return milli


def _parse_line(conn: Any, spec: str) -> tuple[int, int]:
    parts = spec.split(":")
    if len(parts) != 4:
        raise ValidationError(f"--line must be CUSTOMER:SKU:LOT-CODE:UNITS, got {spec!r}")
    customer_code, sku, lot_code, units_text = parts
    try:
        units = int(units_text)
    except ValueError:
        raise ValidationError(f"--line units must be a whole number, got {spec!r}") from None
    lot = find_lot(conn, customer_code=customer_code, sku=sku, lot_code=lot_code)
    return int(lot["id"]), require_positive_int(units, field="units")


def _schedule(args: argparse.Namespace) -> int:
    lines = [_parse_line(args.conn, spec) for spec in args.line]
    return emit_result(
        args,
        tempering.schedule_job(
            args.conn,
            kind=args.kind,
            chamber_code=args.chamber,
            lines=lines,
            target_core_milli=_temp_arg(args.target, args.target_milli, "target"),
            planned_minutes=args.planned_minutes,
            scheduled_start_at=args.start_at,
            rate_cents_per_unit_hour=args.rate_cents_per_unit_hour,
            tolerance_milli=args.tolerance_milli,
            note=args.note,
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    rows = tempering_reports.list_jobs(
        args.conn,
        status=args.status,
        kind=args.kind,
        chamber_code=args.chamber,
        customer_code=args.customer,
        open_only=args.open_only,
        limit=args.limit,
    )
    return emit_rows(args, rows, _JOB_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    job = tempering_reports.get_job(args.conn, args.number)
    return emit_document(
        args,
        job,
        exclude=("lines",),
        sections=(
            (
                "Lines",
                "lines",
                ["lot_code", "sku", "units", "lot_status", "quality_hold", "lot_quarantined"],
            ),
        ),
    )


def _start(args: argparse.Namespace) -> int:
    return emit_result(
        args, tempering.start_job(args.conn, args.number, at=args.at, actor=args.actor)
    )


def _complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tempering.complete_job(
            args.conn,
            args.number,
            achieved_core_milli=_temp_arg(args.achieved, args.achieved_milli, "achieved"),
            at=args.at,
            actor=args.actor,
        ),
    )


def _fail(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tempering.fail_job(
            args.conn, args.number, reason=args.reason, at=args.at, actor=args.actor
        ),
    )


def _cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tempering.cancel_job(args.conn, args.number, reason=args.reason, actor=args.actor),
    )


def _limit(args: argparse.Namespace) -> int:
    if args.max_jobs is None:
        return emit_result(args, tempering_reports.chamber_limit(args.conn, args.chamber))
    return emit_result(
        args,
        tempering_reports.set_chamber_limit(
            args.conn, args.chamber, max_concurrent_jobs=args.max_jobs, actor=args.actor
        ),
    )


def _report(args: argparse.Namespace) -> int:
    outcomes = tempering_reports.job_outcomes(
        args.conn, period_start=args.period_from, period_end=args.period_to
    )
    report: dict[str, Any] = {
        **outcomes,
        "chambers": tempering_reports.chamber_utilization(
            args.conn, period_start=args.period_from, period_end=args.period_to
        ),
        "overdue": tempering_reports.overdue_jobs(args.conn),
    }
    return emit_document(
        args,
        report,
        exclude=("chambers", "overdue", "by_kind"),
        sections=(
            (
                "Chambers",
                "chambers",
                [
                    "chamber_code",
                    "chamber_kind",
                    "busy_minutes",
                    "capacity_minutes",
                    "utilization_basis_points",
                    "jobs_completed",
                    "jobs_failed",
                ],
            ),
            ("Overdue running jobs", "overdue", ["number", "chamber_code", "minutes_overdue"]),
        ),
    )


_bill_preview = bill_preview_handler(
    tempering_billing.preview_tempering_billing,
    exclude=("lines", "jobs"),
    sections=(("Jobs to bill", "jobs", ["number", "finished_at", "charge_cents"]),),
)
_unbilled = unbilled_handler(
    tempering_billing.unbilled_tempering_jobs,
    exclude=("jobs", "buckets", "bucket_cents"),
    sections=(
        (
            "Unbilled jobs",
            "jobs",
            ["number", "kind", "customer_code", "finished_at", "age_days", "charge_display"],
        ),
    ),
)
_billed = billed_handler(
    tempering_billing.billed_tempering_jobs,
    [
        "job_number",
        "customer_code",
        "invoice_number",
        "invoice_status",
        "charge_display",
        "billed_at",
        "active",
    ],
)
_release = release_handler(tempering_billing.release_tempering_jobs)
