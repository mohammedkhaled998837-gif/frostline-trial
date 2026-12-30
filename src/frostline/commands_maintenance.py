"""CLI group: maintenance (equipment, plans, work orders, downtime).

Examples:
    frostline maintenance equipment add COMP-1 "Main compressor" \\
        --kind compressor --chamber FZ-01 --warranty-until 2028-01-31
    frostline maintenance plan add COMP-1-Q COMP-1 "Quarterly service" \\
        --interval-days 90 --checklist "Oil, belts, refrigerant charge"
    frostline maintenance plan due --within-days 14
    frostline maintenance work create "Replace door gasket" \\
        --equipment DOOR-1 --priority high --assignee sam
    frostline maintenance work complete WO-2026-0001 --cost-cents 12500
    frostline maintenance downtime log --chamber FZ-01 \\
        --reason "Compressor trip" --started-at 2026-12-26T03:00:00Z
    frostline maintenance calibration due --within-days 30
    frostline maintenance calibration record SENS-1 --certificate CAL-88
    frostline maintenance report summary
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import maintenance, maintenance_work
from frostline.command_common import emit_result, group, list_handler


def _equipment_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.create_equipment(
            args.conn,
            code=args.code,
            name=args.name,
            kind=args.kind,
            chamber_code=args.chamber,
            site_code=args.site,
            manufacturer=args.manufacturer,
            model=args.model,
            serial_number=args.serial,
            installed_on=args.installed_on,
            warranty_until=args.warranty_until,
            note=args.note,
            actor=args.actor,
        ),
    )


_equipment_list = list_handler(
    maintenance.list_equipment,
    [
        "code",
        "name",
        "kind",
        "status",
        "chamber_code",
        "site_code",
        "open_work_orders",
        "next_plan_due_on",
    ],
    (
        ("kind", "kind"),
        ("status", "status"),
        ("chamber_code", "chamber"),
        ("site_code", "site"),
        ("limit", "limit"),
    ),
)


def _equipment_show(args: argparse.Namespace) -> int:
    return emit_result(args, maintenance.get_equipment(args.conn, args.code))


def _equipment_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.set_equipment_status(
            args.conn, args.code, status=args.status, actor=args.actor
        ),
    )


def _plan_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.create_plan(
            args.conn,
            code=args.code,
            equipment_code=args.equipment,
            title=args.title,
            interval_days=args.interval_days,
            checklist=args.checklist,
            first_due_on=args.first_due,
            last_done_on=args.last_done,
            actor=args.actor,
        ),
    )


_plan_list = list_handler(
    maintenance.list_plans,
    [
        "code",
        "equipment_code",
        "title",
        "interval_days",
        "status",
        "next_due_on",
        "days_until_due",
        "overdue",
    ],
    (
        ("equipment_code", "equipment"),
        ("status", "status"),
        ("as_of", "as_of"),
        ("limit", "limit"),
    ),
)


def _plan_show(args: argparse.Namespace) -> int:
    return emit_result(args, maintenance.get_plan(args.conn, args.code, as_of=args.as_of))


_plan_due = list_handler(
    maintenance.due_plans,
    ["code", "equipment_code", "title", "next_due_on", "days_until_due", "overdue"],
    (("within_days", "within_days"), ("as_of", "as_of")),
)


def _plan_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.set_plan_status(args.conn, args.code, status=args.status, actor=args.actor),
    )


def _plan_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.complete_plan(args.conn, args.code, done_on=args.done_on, actor=args.actor),
    )


def _work_create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.create_work_order(
            args.conn,
            title=args.title,
            equipment_code=args.equipment,
            plan_code=args.plan,
            chamber_code=args.chamber,
            description=args.description,
            priority=args.priority,
            assignee=args.assignee,
            scheduled_for=args.scheduled_for,
            actor=args.actor,
        ),
    )


_work_list = list_handler(
    maintenance_work.list_work_orders,
    [
        "number",
        "title",
        "priority",
        "status",
        "assignee",
        "equipment_code",
        "scheduled_for",
        "age_days",
        "overdue",
    ],
    (
        ("status", "status"),
        ("equipment_code", "equipment"),
        ("open_only", "open"),
        ("as_of", "as_of"),
        ("limit", "limit"),
    ),
)


def _work_show(args: argparse.Namespace) -> int:
    return emit_result(
        args, maintenance_work.get_work_order(args.conn, args.number, as_of=args.as_of)
    )


def _work_start(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.start_work_order(
            args.conn, args.number, assignee=args.assignee, actor=args.actor
        ),
    )


def _work_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.complete_work_order(
            args.conn,
            args.number,
            cost_cents=args.cost_cents,
            downtime_minutes=args.downtime_minutes,
            resolution_note=args.note,
            completed_at=args.completed_at,
            complete_plan_too=args.complete_plan,
            actor=args.actor,
        ),
    )


def _work_cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.cancel_work_order(
            args.conn, args.number, reason=args.reason, actor=args.actor
        ),
    )


def _downtime_log(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.log_downtime(
            args.conn,
            reason=args.reason,
            equipment_code=args.equipment,
            chamber_code=args.chamber,
            work_order_number=args.work_order,
            started_at=args.started_at,
            ended_at=args.ended_at,
            actor=args.actor,
        ),
    )


def _downtime_end(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.end_downtime(args.conn, args.id, ended_at=args.ended_at, actor=args.actor),
    )


_downtime_list = list_handler(
    maintenance_work.list_downtime,
    [
        "id",
        "chamber_code",
        "equipment_code",
        "started_at",
        "ended_at",
        "minutes",
        "open",
        "reason",
    ],
    (
        ("chamber_code", "chamber"),
        ("equipment_code", "equipment"),
        ("open_only", "open"),
        ("limit", "limit"),
    ),
)


_calibration_due = list_handler(
    maintenance.list_calibration_due,
    [
        "code",
        "chamber_code",
        "status",
        "calibration_due_at",
        "days_until_due",
        "overdue",
        "never_calibrated",
        "calibration_records",
    ],
    (("within_days", "within_days"), ("as_of", "as_of")),
)


def _calibration_record(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance.record_calibration(
            args.conn,
            args.sensor,
            calibrated_at=args.calibrated_at,
            due_at=args.due_at,
            interval_days=args.interval_days,
            certificate_ref=args.certificate,
            note=args.note,
            actor=args.actor,
        ),
    )


def _report_summary(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        maintenance_work.maintenance_summary(
            args.conn, as_of=args.as_of, within_days=args.within_days
        ),
    )


_report_downtime = list_handler(
    maintenance_work.downtime_by_chamber,
    ["chamber_code", "events", "closed_minutes", "open_events"],
    (("since", "since"), ("until", "until")),
)

_report_cost = list_handler(
    maintenance_work.cost_by_equipment,
    ["equipment_code", "work_orders", "cost_cents", "downtime_minutes"],
    (("since", "since"), ("until", "until")),
)


from frostline.maintenance_cli_register import (  # noqa: E402
    _register_calibration_and_reports,
    _register_downtime,
    _register_equipment,
    _register_plans,
    _register_work,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "maintenance", "equipment, plans, work orders, downtime")
    _register_equipment(leaves)
    _register_plans(leaves)
    _register_work(leaves)
    _register_downtime(leaves)
    _register_calibration_and_reports(leaves)
