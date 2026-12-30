"""CLI group: labour (workers, shifts, tasks, cost reports).

Examples:
    frostline labour worker add W-01 "Sam Picker" --role picker --rate 18.50
    frostline labour worker list --status active
    frostline labour shift add W-01 2026-12-26T06:00:00Z 2026-12-26T16:00:00Z \\
        --break-minutes 30 --standard-minutes 480 --overtime-bps 15000
    frostline labour task add pick "Pick order ORD-1001" --planned-minutes 45 \\
        --reference-kind order --reference-code ORD-1001 --priority high
    frostline labour task assign 1 W-01 --shift 1
    frostline labour task start 1
    frostline labour task complete 1 --actual-minutes 52
    frostline labour report cost --since 2026-12-01 --until 2026-12-31
    frostline labour report throughput --since 2026-12-01 --until 2026-12-31
    frostline labour report aging
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import labour, labour_tasks
from frostline.command_common import emit_result, emit_rows, group
from frostline.money import parse_cents

WORKER_COLUMNS = ["code", "name", "role", "hourly_rate", "status"]
SHIFT_COLUMNS = [
    "id",
    "worker_code",
    "starts_at",
    "ends_at",
    "paid_minutes",
    "overtime_minutes",
    "pay",
]
TASK_COLUMNS = [
    "id",
    "number",
    "kind",
    "title",
    "priority",
    "status",
    "worker_code",
    "planned_minutes",
    "actual_minutes",
]


def _worker_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour.create_worker(
            args.conn,
            code=args.code,
            name=args.name,
            role=args.role,
            hourly_rate_cents=parse_cents(args.rate, field="rate") if args.rate else 0,
            note=args.note,
            actor=args.actor,
        ),
    )


def _worker_list(args: argparse.Namespace) -> int:
    rows = labour.list_workers(args.conn, status=args.status, limit=args.limit)
    return emit_rows(args, rows, WORKER_COLUMNS)


def _worker_show(args: argparse.Namespace) -> int:
    return emit_result(args, labour.get_worker(args.conn, args.code))


def _worker_update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour.update_worker(
            args.conn,
            args.code,
            name=args.name,
            role=args.role,
            hourly_rate_cents=(
                parse_cents(args.rate, field="rate") if args.rate is not None else None
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _worker_status(args: argparse.Namespace) -> int:
    return emit_result(
        args, labour.set_worker_status(args.conn, args.code, args.status, actor=args.actor)
    )


def _shift_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour.create_shift(
            args.conn,
            args.worker,
            starts_at=args.starts_at,
            ends_at=args.ends_at,
            break_minutes=args.break_minutes,
            standard_minutes=args.standard_minutes,
            overtime_multiplier_bps=args.overtime_bps,
            note=args.note,
            actor=args.actor,
        ),
    )


def _shift_list(args: argparse.Namespace) -> int:
    rows = labour.list_shifts(
        args.conn,
        worker_code=args.worker,
        since=args.since,
        until=args.until,
        limit=args.limit,
    )
    return emit_rows(args, rows, SHIFT_COLUMNS)


def _shift_show(args: argparse.Namespace) -> int:
    return emit_result(args, labour.get_shift(args.conn, args.shift_id))


def _task_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour_tasks.create_task(
            args.conn,
            kind=args.kind,
            title=args.title,
            planned_minutes=args.planned_minutes,
            priority=args.priority,
            reference_kind=args.reference_kind or "",
            reference_code=args.reference_code or "",
            window_start=args.window_start or "",
            window_end=args.window_end or "",
            note=args.note,
            actor=args.actor,
        ),
    )


def _task_list(args: argparse.Namespace) -> int:
    rows = labour_tasks.list_tasks(
        args.conn,
        status=args.status,
        worker_code=args.worker,
        kind=args.kind,
        limit=args.limit,
    )
    return emit_rows(args, rows, TASK_COLUMNS)


def _task_show(args: argparse.Namespace) -> int:
    return emit_result(args, labour_tasks.get_task(args.conn, args.task_id))


def _task_assign(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour_tasks.assign_task(
            args.conn, args.task_id, args.worker, shift_id=args.shift, actor=args.actor
        ),
    )


def _task_unassign(args: argparse.Namespace) -> int:
    return emit_result(args, labour_tasks.unassign_task(args.conn, args.task_id, actor=args.actor))


def _task_start(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour_tasks.start_task(
            args.conn, args.task_id, started_at=args.at or "", actor=args.actor
        ),
    )


def _task_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        labour_tasks.complete_task(
            args.conn,
            args.task_id,
            actual_minutes=args.actual_minutes,
            completed_at=args.at or "",
            actor=args.actor,
        ),
    )


def _task_cancel(args: argparse.Namespace) -> int:
    return emit_result(args, labour_tasks.cancel_task(args.conn, args.task_id, actor=args.actor))


from frostline.labour_cli_analytics import _report_aging as _report_aging  # noqa: E402, PLC0414
from frostline.labour_cli_analytics import _report_cost as _report_cost  # noqa: E402, PLC0414
from frostline.labour_cli_analytics import (  # noqa: E402
    _report_throughput as _report_throughput,  # noqa: PLC0414
)
from frostline.labour_cli_register import (  # noqa: E402
    _register_report,
    _register_shift,
    _register_task,
    _register_worker,
)


def register(subparsers: Any) -> None:
    labour_group = group(subparsers, "labour", "Workers, shifts, and tasks")
    _register_worker(labour_group)
    _register_shift(labour_group)
    _register_task(labour_group)
    _register_report(labour_group)
