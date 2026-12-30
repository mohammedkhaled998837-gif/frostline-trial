"""CLI group: documents (document register and retention).

Examples:
    frostline documents policy set PROCEDURE --years 7
    frostline documents create "Chamber defrost procedure" \\
        --category PROCEDURE --owner qa.lead --site NORTH
    frostline documents submit DOC-2026-0001
    frostline documents approve DOC-2026-0001 --by ops.manager
    frostline documents ack-require DOC-2026-0001 W-101 W-102
    frostline documents ack DOC-2026-0001 W-101
    frostline documents report review-due --within-days 60
    frostline documents obsolete DOC-2026-0001 --reason "Replaced"
    frostline documents report disposition
    frostline documents dispose DOC-2026-0001 --method destroy --by qa.lead

Retention is policy per category; the disposition due date is
derived from the obsolete date, and a legal hold blocks
disposition whatever the dates say.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import documents, documents_reports
from frostline.command_common import (
    emit_document,
    emit_report_rows,
    emit_result,
    emit_rows,
    group,
)

POLICY_COLUMNS = ["category", "retention_years", "disposition_action", "description"]
DOCUMENT_COLUMNS = [
    "number",
    "title",
    "category",
    "owner",
    "site_code",
    "status",
    "current_version",
    "review_due_date",
    "legal_hold",
]
VERSION_COLUMNS = ["version_no", "change_summary", "author", "created_at", "current"]
REVIEW_COLUMNS = [
    "number",
    "title",
    "category",
    "owner",
    "review_due_date",
    "days_until_due",
    "overdue",
]
DISPOSITION_COLUMNS = [
    "number",
    "title",
    "category",
    "obsolete_date",
    "disposition_due_date",
    "legal_hold",
]
ACK_COLUMNS = ["number", "title", "version_no", "required", "acknowledged", "compliance_bp"]
CATEGORY_COLUMNS = ["category", "documents", "approved", "obsolete"]


def _policy_set(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.set_retention_policy(
            args.conn,
            category=args.category,
            retention_years=args.years,
            disposition_action=args.action,
            description=args.description,
            actor=args.actor,
        ),
    )


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.create_document(
            args.conn,
            title=args.title,
            category=args.category,
            owner=args.owner,
            site_code=args.site,
            review_interval_months=args.review_months,
            change_summary=args.summary,
            actor=args.actor,
        ),
    )


def _show(args: argparse.Namespace) -> int:
    return emit_document(
        args,
        documents.get_document(args.conn, args.number),
        exclude=("versions",),
        sections=(("Versions", "versions", VERSION_COLUMNS),),
    )


def _update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.update_document(
            args.conn,
            args.number,
            title=args.title,
            category=args.category,
            owner=args.owner,
            site_code=args.site,
            clear_site=args.clear_site,
            review_interval_months=args.review_months,
            actor=args.actor,
        ),
    )


def _version_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.add_version(
            args.conn,
            args.number,
            change_summary=args.summary,
            author=args.author,
            actor=args.actor,
        ),
    )


def _report_review_due(args: argparse.Namespace) -> int:
    report = documents_reports.review_due_report(
        args.conn, as_of=args.as_of, within_days=args.within_days
    )
    return emit_report_rows(args, report, report["documents"], REVIEW_COLUMNS)


def _report_disposition(args: argparse.Namespace) -> int:
    report = documents_reports.disposition_due_report(
        args.conn, as_of=args.as_of, within_days=args.within_days
    )
    if args.json:
        return emit_result(args, report)
    rows = report["due"] + report["on_hold"] + report["no_policy"]
    return emit_rows(args, rows, DISPOSITION_COLUMNS)


def _report_acknowledgements(args: argparse.Namespace) -> int:
    report = documents_reports.acknowledgement_report(
        args.conn, number=args.number, outstanding_only=args.outstanding
    )
    return emit_report_rows(args, report, report["documents"], ACK_COLUMNS)


def _report_summary(args: argparse.Namespace) -> int:
    report = documents_reports.register_summary(args.conn)
    return emit_report_rows(args, report, report["by_category"], CATEGORY_COLUMNS)


def register(subparsers: Any) -> None:
    """Register the ``documents`` command group."""
    leaves = group(subparsers, "documents", "document register and retention")
    _register_register(leaves)
    _register_workflow(leaves)
    _register_reports(leaves)


# Re-exported before the registration import below, which reads these
# handlers back from this module.
from frostline.documents_cli_workflow import _ack as _ack  # noqa: E402, I001, PLC0414
from frostline.documents_cli_workflow import _ack_require as _ack_require  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _approve as _approve  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _dispose as _dispose  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _hold as _hold  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _obsolete as _obsolete  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _release_hold as _release_hold  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _return as _return  # noqa: E402, PLC0414
from frostline.documents_cli_workflow import _submit as _submit  # noqa: E402, PLC0414
from frostline.documents_cli_register import (  # noqa: E402
    _register_register,
    _register_reports,
    _register_workflow,
)
