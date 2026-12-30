"""CLI group: quality (HACCP checklists, inspections, NCRs, actions).

Examples:
    frostline quality checklist create DAILY-PROBE "Daily probe checks"
    frostline quality checklist add-item DAILY-PROBE \\
        --prompt "Freezer air temperature" --type numeric \\
        --min -25 --max -18 --unit C --severity critical
    frostline quality inspection schedule DAILY-PROBE \\
        --chamber FZ-01 --date 2026-12-27 --assigned sam
    frostline quality inspection record 1 --item 1 --measured -19.5
    frostline quality inspection complete 1
    frostline quality ncr list --status open
    frostline quality action add 1 --title "Replace door gasket" \\
        --owner sam --due 2026-12-30
    frostline quality summary
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import quality, quality_actions
from frostline.command_common import emit_result, group, leaf
from frostline.quality_render import emit_checklist as _emit_checklist
from frostline.quality_render import emit_ncr as _emit_ncr
from frostline.quality_render import parse_milli as _milli
from frostline.render import emit, print_record, print_table


def _checklist_create(args: argparse.Namespace) -> int:
    payload = quality.create_checklist(
        args.conn, code=args.code, name=args.name, description=args.description, actor=args.actor
    )
    return _emit_checklist(args, payload)


def _checklist_add_item(args: argparse.Namespace) -> int:
    payload = quality.add_checklist_item(
        args.conn,
        args.code,
        prompt=args.prompt,
        check_type=args.type,
        min_milli=_milli(args.min, field="item minimum"),
        max_milli=_milli(args.max, field="item maximum"),
        unit=args.unit,
        severity_on_fail=args.severity,
        required=not args.optional,
        actor=args.actor,
    )
    return _emit_checklist(args, payload)


def _checklist_show(args: argparse.Namespace) -> int:
    return _emit_checklist(args, quality.get_checklist(args.conn, args.code))


def _checklist_list(args: argparse.Namespace) -> int:
    return emit_result(
        args, quality.list_checklists(args.conn, status=args.status, limit=args.limit)
    )


def _checklist_retire(args: argparse.Namespace) -> int:
    return _emit_checklist(args, quality.retire_checklist(args.conn, args.code, actor=args.actor))


def _ncr_raise(args: argparse.Namespace) -> int:
    payload = quality_actions.raise_nonconformance(
        args.conn,
        title=args.title,
        severity=args.severity,
        description=args.description,
        chamber_code=args.chamber,
        lot_reference=args.lot,
        excursion_id=args.excursion,
        actor=args.actor,
    )
    return _emit_ncr(args, payload)


def _ncr_list(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality.list_nonconformances(
            args.conn,
            status=args.status,
            severity=args.severity,
            chamber_code=args.chamber,
            limit=args.limit,
        ),
    )


def _ncr_show(args: argparse.Namespace) -> int:
    return _emit_ncr(args, quality_actions.get_nonconformance(args.conn, args.ncr_id))


def _ncr_contain(args: argparse.Namespace) -> int:
    payload = quality_actions.contain_nonconformance(
        args.conn, args.ncr_id, note=args.note, actor=args.actor
    )
    return _emit_ncr(args, payload)


def _ncr_close(args: argparse.Namespace) -> int:
    payload = quality_actions.close_nonconformance(
        args.conn, args.ncr_id, note=args.note, actor=args.actor
    )
    return _emit_ncr(args, payload)


def _ncr_void(args: argparse.Namespace) -> int:
    payload = quality_actions.void_nonconformance(
        args.conn, args.ncr_id, reason=args.reason, actor=args.actor
    )
    return _emit_ncr(args, payload)


def _summary(args: argparse.Namespace) -> int:
    payload = quality.quality_summary(args.conn, as_of=args.as_of)
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record(
        {
            "as_of": payload["as_of"],
            "open_nonconformances": payload["open_nonconformances"],
            **{f"open_{k}": v for k, v in payload["open_by_severity"].items()},
            **{f"age_{k}": v for k, v in payload["open_by_age"].items()},
            "item_pass": payload["item_outcomes"]["pass"],
            "item_fail": payload["item_outcomes"]["fail"],
            "item_na": payload["item_outcomes"]["na"],
        }
    )
    if payload["overdue_inspections"]:
        print("overdue inspections")
        print_table(
            ["id", "checklist", "chamber", "area", "scheduled", "status"],
            [
                [
                    r["id"],
                    r["checklist_code"],
                    r["chamber_code"],
                    r["area"],
                    r["scheduled_for"],
                    r["status"],
                ]
                for r in payload["overdue_inspections"]
            ],
        )
    if payload["overdue_actions"]:
        print("overdue corrective actions")
        print_table(
            ["id", "ncr", "title", "owner", "due", "status"],
            [
                [r["id"], r["ncr_number"], r["title"], r["owner"], r["due_date"], r["status"]]
                for r in payload["overdue_actions"]
            ],
        )
    if payload["checklist_pass_rates"]:
        print("checklist pass rates")
        print_table(
            ["checklist", "completed", "passed", "failed", "pass %"],
            [
                [
                    r["checklist_code"],
                    r["completed"],
                    r["passed"],
                    r["failed"],
                    r["pass_rate_percent"],
                ]
                for r in payload["checklist_pass_rates"]
            ],
        )
    return 0


from frostline.quality_cli_actions import _action_add as _action_add  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_cancel as _action_cancel  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_complete as _action_complete  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_list as _action_list  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_reject as _action_reject  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_start as _action_start  # noqa: E402, PLC0414
from frostline.quality_cli_actions import _action_verify as _action_verify  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_cancel as _inspection_cancel  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_complete as _inspection_complete  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_due as _inspection_due  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_list as _inspection_list  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_record as _inspection_record  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_schedule as _inspection_schedule  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_show as _inspection_show  # noqa: E402, PLC0414
from frostline.quality_cli_inspection import _inspection_start as _inspection_start  # noqa: E402, PLC0414
from frostline.quality_cli_register import (  # noqa: E402
    _register_action,
    _register_checklist,
    _register_inspection,
    _register_ncr,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "quality", "HACCP checklists, inspections, NCRs")
    _register_checklist(leaves)
    _register_inspection(leaves)
    _register_ncr(leaves)
    _register_action(leaves)
    summary = leaf(leaves, "summary", "quality summary report", _summary)
    summary.add_argument("--as-of", default=None, help="YYYY-MM-DD")
