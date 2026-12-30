"""Recall CLI read-side handlers: listing and reports."""

from __future__ import annotations

import argparse

from frostline import recall, recall_reports
from frostline.command_common import emit_document, emit_report_rows, emit_rows
from frostline.errors import ValidationError

_LIST_COLUMNS = [
    "number",
    "customer_code",
    "sku",
    "status",
    "severity",
    "affected_lot_count",
    "on_hand_units_at_open",
    "shipped_units",
    "outstanding_units",
    "blocked_lot_count",
]


def _list(args: argparse.Namespace) -> int:
    rows = recall.list_recalls(
        args.conn, status=args.status, customer_code=args.customer, limit=args.limit
    )
    return emit_rows(args, rows, _LIST_COLUMNS)


def _report(args: argparse.Namespace) -> int:
    if args.aging:
        report = recall_reports.open_recall_aging(args.conn, as_of=args.as_of)
        return emit_report_rows(
            args,
            report,
            report["recalls"],
            ["number", "status", "severity", "age_days", "outstanding_units", "lots_blocked"],
        )
    if not args.number and not args.exposure:
        raise ValidationError("recall report needs a recall number (or --aging/--exposure)")
    if args.notifications:
        report = recall_reports.notification_list(
            args.conn, args.number, only_unnotified=args.unnotified
        )
        return emit_report_rows(
            args,
            report,
            report["customers"],
            [
                "customer_code",
                "customer_email",
                "customer_phone",
                "shipped_units",
                "outstanding_units",
                "notified_at",
            ],
        )
    if args.exposure:
        report = recall_reports.customer_exposure(
            args.conn,
            number=args.number,
            customer_code=args.customer,
            status=args.status,
        )
        return emit_report_rows(
            args,
            report,
            report["customers"],
            [
                "customer_code",
                "recall_count",
                "shipped_units",
                "accounted_units",
                "outstanding_units",
                "recovery_rate_bp",
            ],
        )
    summary = recall_reports.recall_summary(args.conn, args.number)
    return emit_document(args, summary)
