"""CLI group: risks (risk register and assessments).

Examples:
    frostline risks create temperature "Compressor failure in FZ-01" \\
        --likelihood 3 --impact 5 --owner maintenance --chamber FZ-01
    frostline risks control add RSK-2026-0001 \\
        "Standby compressor auto-start" --effectiveness partial
    frostline risks assess RSK-2026-0001 --likelihood 2 --impact 5 \\
        --by qa-lead --note "Standby covers single failure"
    frostline risks action add RSK-2026-0001 \\
        "Second standby unit" --owner engineering --due 2027-03-31 \\
        --target-likelihood 1 --target-impact 5
    frostline risks treat RSK-2026-0001
    frostline risks report heat-map
    frostline risks report overdue-reviews

Scores are likelihood x impact on a 5x5 matrix; the residual score
credits the controls in place. Acceptance needs a named accepter
and a reason, and accepted risks stay on the review cycle.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import risks
from frostline.command_common import (
    emit_document,
    emit_result,
    emit_rows,
    group,
)

CONTROL_COLUMNS = ["id", "kind", "description", "effectiveness", "status", "owner"]
ACTION_COLUMNS = ["id", "description", "owner", "due_date", "status"]
REVIEW_COLUMNS = ["reviewed_on", "kind", "likelihood", "impact", "score", "reviewer", "note"]


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.create_risk(
            args.conn,
            category=args.category,
            title=args.title,
            likelihood=args.likelihood,
            impact=args.impact,
            owner=args.owner,
            description=args.description,
            cause=args.cause,
            consequence=args.consequence,
            site_code=args.site,
            chamber_code=args.chamber,
            identified_by=args.identified_by,
            identified_on=args.identified_on,
            review_interval_days=args.review_interval_days,
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    rows = risks.list_risks(
        args.conn,
        status=args.status,
        category=args.category,
        owner=args.owner,
        site_code=args.site,
        chamber_code=args.chamber,
        band=args.band,
        min_score=args.min_score,
        search=args.search,
        limit=args.limit,
    )
    return emit_rows(args, rows, RISK_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    record = risks.get_risk(args.conn, args.number)
    return emit_document(
        args,
        record,
        exclude=("controls", "actions", "reviews"),
        sections=(
            ("Controls", "controls", CONTROL_COLUMNS),
            ("Treatment actions", "actions", ACTION_COLUMNS),
            ("Assessments and reviews", "reviews", REVIEW_COLUMNS),
        ),
    )


def _judge_handler(judge_fn: Any) -> Any:
    """Handler for the assess/review leaves, which share arguments."""

    def handler(args: argparse.Namespace) -> int:
        return emit_result(
            args,
            judge_fn(
                args.conn,
                args.number,
                likelihood=args.likelihood,
                impact=args.impact,
                reviewer=args.by,
                note=args.note,
                reviewed_on=args.on,
                actor=args.actor,
            ),
        )

    return handler


_assess = _judge_handler(risks.assess_risk)
_review = _judge_handler(risks.review_risk)


def _control_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.add_control(
            args.conn,
            args.number,
            description=args.description,
            kind=args.kind,
            effectiveness=args.effectiveness,
            status=args.status,
            owner=args.owner,
            actor=args.actor,
        ),
    )


def _control_list(args: argparse.Namespace) -> int:
    rows = risks.list_controls(args.conn, args.number, status=args.status)
    return emit_rows(args, rows, CONTROL_COLUMNS)


def _control_retire(args: argparse.Namespace) -> int:
    return emit_result(args, risks.retire_control(args.conn, args.control_id, actor=args.actor))


def _action_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.add_action(
            args.conn,
            args.number,
            description=args.description,
            owner=args.owner,
            due_date=args.due,
            target_likelihood=args.target_likelihood,
            target_impact=args.target_impact,
            actor=args.actor,
        ),
    )


def _action_list(args: argparse.Namespace) -> int:
    rows = risks.list_actions(args.conn, args.number, status=args.status)
    return emit_rows(args, rows, ACTION_COLUMNS)


def _action_start(args: argparse.Namespace) -> int:
    return emit_result(args, risks.start_action(args.conn, args.action_id, actor=args.actor))


def _action_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        risks.complete_action(
            args.conn,
            args.action_id,
            completion_note=args.note,
            completed_at=args.at,
            actor=args.actor,
        ),
    )


def _action_cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args, risks.cancel_action(args.conn, args.action_id, reason=args.reason, actor=args.actor)
    )


# Workflow/report names bind first: risks_cli_register imports them from here.
from frostline.risks_cli_workflow_reports import MATRIX_COLUMNS as MATRIX_COLUMNS  # noqa: E402, I001, PLC0414
from frostline.risks_cli_workflow_reports import (  # noqa: E402
    OVERDUE_ACTION_COLUMNS as OVERDUE_ACTION_COLUMNS,  # noqa: PLC0414
)
from frostline.risks_cli_workflow_reports import (  # noqa: E402
    OVERDUE_REVIEW_COLUMNS as OVERDUE_REVIEW_COLUMNS,  # noqa: PLC0414
)
from frostline.risks_cli_workflow_reports import RISK_COLUMNS as RISK_COLUMNS  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _accept as _accept  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _close as _close  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _monitor as _monitor  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _owner as _owner  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _reopen as _reopen  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _report_heat_map as _report_heat_map  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import (  # noqa: E402
    _report_overdue_actions as _report_overdue_actions,  # noqa: PLC0414
)
from frostline.risks_cli_workflow_reports import (  # noqa: E402
    _report_overdue_reviews as _report_overdue_reviews,  # noqa: PLC0414
)
from frostline.risks_cli_workflow_reports import _report_top as _report_top  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _review_interval as _review_interval  # noqa: E402, PLC0414
from frostline.risks_cli_workflow_reports import _treat as _treat  # noqa: E402, PLC0414
from frostline.risks_cli_register import (  # noqa: E402
    _register_controls_actions,
    _register_register,
    _register_report,
    _register_workflow,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "risks", "risk register and assessments")
    _register_register(leaves)
    _register_controls_actions(leaves)
    _register_workflow(leaves)
    _register_report(leaves)
