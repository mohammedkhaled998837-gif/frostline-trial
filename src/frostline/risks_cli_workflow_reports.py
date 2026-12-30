"""CLI leaf handlers for risk workflow transitions and reports.

Split from :mod:`frostline.commands_risks` (which owns the register,
control, and action leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import risks, risks_reports
from frostline.command_common import emit_report_rows, emit_result

RISK_COLUMNS = [
    "number",
    "category",
    "status",
    "title",
    "owner",
    "inherent_score",
    "residual_score",
    "effective_band",
    "next_review_date",
    "open_action_count",
]
MATRIX_COLUMNS = ["likelihood", "impact_1", "impact_2", "impact_3", "impact_4", "impact_5", "total"]
OVERDUE_REVIEW_COLUMNS = [
    "number",
    "title",
    "owner",
    "status",
    "effective_score",
    "effective_band",
    "next_review_date",
    "days_overdue",
]
OVERDUE_ACTION_COLUMNS = [
    "risk_number",
    "risk_effective_score",
    "id",
    "owner",
    "due_date",
    "days_overdue",
    "description",
]


def _treat(args: argparse.Namespace) -> int:
    return emit_result(args, risks.start_treatment(args.conn, args.number, actor=args.actor))


def _monitor(args: argparse.Namespace) -> int:
    return emit_result(args, risks.start_monitoring(args.conn, args.number, actor=args.actor))


def _accept(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.accept_risk(
            args.conn, args.number, accepted_by=args.by, note=args.note, actor=args.actor
        ),
    )


def _close(args: argparse.Namespace) -> int:
    return emit_result(
        args, risks.close_risk(args.conn, args.number, note=args.note, actor=args.actor)
    )


def _reopen(args: argparse.Namespace) -> int:
    return emit_result(
        args, risks.reopen_risk(args.conn, args.number, reason=args.reason, actor=args.actor)
    )


def _owner(args: argparse.Namespace) -> int:
    return emit_result(
        args, risks.reassign_owner(args.conn, args.number, owner=args.owner, actor=args.actor)
    )


def _review_interval(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.set_review_interval(args.conn, args.number, days=args.days, actor=args.actor),
    )


def _report_heat_map(args: argparse.Namespace) -> int:
    report = risks_reports.heat_map(
        args.conn,
        site_code=args.site,
        chamber_code=args.chamber,
        category=args.category,
        include_closed=args.include_closed,
    )
    return emit_report_rows(args, report, report["matrix"], MATRIX_COLUMNS)


def _report_overdue_reviews(args: argparse.Namespace) -> int:
    report = risks_reports.overdue_reviews(args.conn, as_of=args.as_of, owner=args.owner)
    return emit_report_rows(args, report, report["risks"], OVERDUE_REVIEW_COLUMNS)


def _report_overdue_actions(args: argparse.Namespace) -> int:
    report = risks_reports.overdue_actions(args.conn, as_of=args.as_of, owner=args.owner)
    return emit_report_rows(args, report, report["actions"], OVERDUE_ACTION_COLUMNS)


def _report_top(args: argparse.Namespace) -> int:
    report = risks_reports.top_risks(args.conn, limit=args.limit)
    return emit_report_rows(args, report, report["risks"], RISK_COLUMNS)
