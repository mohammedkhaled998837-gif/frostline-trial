"""CLI registration for the labour group leaves.

Split from :mod:`frostline.commands_labour` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import labour, labour_tasks
from frostline.command_common import group, leaf
from frostline.commands_labour import (
    _report_aging,
    _report_cost,
    _report_throughput,
    _shift_add,
    _shift_list,
    _shift_show,
    _task_add,
    _task_assign,
    _task_cancel,
    _task_complete,
    _task_list,
    _task_show,
    _task_start,
    _task_unassign,
    _worker_add,
    _worker_list,
    _worker_show,
    _worker_status,
    _worker_update,
)


def _register_worker(labour_group: Any) -> None:
    worker = group(labour_group, "worker", "Worker roster")
    add = leaf(worker, "add", "Register a worker", _worker_add)
    add.add_argument("code", help="worker code, e.g. W-01")
    add.add_argument("name", help="worker name")
    add.add_argument("--role", default="", help="role, e.g. picker")
    add.add_argument("--rate", help="hourly rate like 18.50")
    add.add_argument("--note", default="", help="free-text note")
    listing = leaf(worker, "list", "List workers", _worker_list)
    listing.add_argument("--status", choices=list(labour.WORKER_STATUSES))
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(worker, "show", "Show one worker", _worker_show)
    show.add_argument("code")
    update = leaf(worker, "update", "Update worker details", _worker_update)
    update.add_argument("code")
    update.add_argument("--name")
    update.add_argument("--role")
    update.add_argument("--rate", help="new hourly rate like 19.25")
    update.add_argument("--note")
    status = leaf(worker, "status", "Set worker status", _worker_status)
    status.add_argument("code")
    status.add_argument("status", choices=list(labour.WORKER_STATUSES))


def _register_shift(labour_group: Any) -> None:
    shift = group(labour_group, "shift", "Rostered shifts")
    shift_add = leaf(shift, "add", "Roster a shift", _shift_add)
    shift_add.add_argument("worker", help="worker code")
    shift_add.add_argument("starts_at", help="shift start, UTC ISO timestamp")
    shift_add.add_argument("ends_at", help="shift end, UTC ISO timestamp")
    shift_add.add_argument("--break-minutes", type=int, default=0)
    # The site's labour policy; both values are required, with no
    # built-in default, because working time and overtime premia
    # are set by law and contract at each site.
    shift_add.add_argument(
        "--standard-minutes",
        type=int,
        required=True,
        help="plain-time minutes per shift, per the site labour policy (no default)",
    )
    shift_add.add_argument(
        "--overtime-bps",
        type=int,
        required=True,
        help=(
            "overtime multiplier in basis points, per the site labour "
            "policy, e.g. 15000 = time-and-a-half (no default)"
        ),
    )
    shift_add.add_argument("--note", default="")
    shift_list = leaf(shift, "list", "List shifts", _shift_list)
    shift_list.add_argument("--worker", help="worker code")
    shift_list.add_argument("--since", help="shifts starting at or after this timestamp")
    shift_list.add_argument("--until", help="shifts starting at or before this timestamp")
    shift_list.add_argument("--limit", type=int, default=200)
    shift_show = leaf(shift, "show", "Show one shift with pay", _shift_show)
    shift_show.add_argument("shift_id", type=int)


def _register_task(labour_group: Any) -> None:
    task = group(labour_group, "task", "Work tasks")
    task_add = leaf(task, "add", "Raise a task", _task_add)
    task_add.add_argument("kind", choices=list(labour_tasks.TASK_KINDS))
    task_add.add_argument("title")
    task_add.add_argument("--planned-minutes", type=int, required=True)
    task_add.add_argument(
        "--priority", choices=list(labour_tasks.TASK_PRIORITIES), default="normal"
    )
    task_add.add_argument("--reference-kind", choices=list(labour_tasks.REFERENCE_KINDS))
    task_add.add_argument("--reference-code")
    task_add.add_argument("--window-start", help="window start, UTC ISO timestamp")
    task_add.add_argument("--window-end", help="window end, UTC ISO timestamp")
    task_add.add_argument("--note", default="")
    task_list = leaf(task, "list", "List tasks", _task_list)
    task_list.add_argument("--status", choices=list(labour_tasks.TASK_STATUSES))
    task_list.add_argument("--worker", help="worker code")
    task_list.add_argument("--kind", choices=list(labour_tasks.TASK_KINDS))
    task_list.add_argument("--limit", type=int, default=200)
    task_show = leaf(task, "show", "Show one task", _task_show)
    task_show.add_argument("task_id", type=int)
    assign = leaf(task, "assign", "Assign a task to a worker", _task_assign)
    assign.add_argument("task_id", type=int)
    assign.add_argument("worker", help="worker code")
    assign.add_argument("--shift", type=int, help="shift id covering the task")
    unassign = leaf(task, "unassign", "Return a task to the open pool", _task_unassign)
    unassign.add_argument("task_id", type=int)
    start = leaf(task, "start", "Start an assigned task", _task_start)
    start.add_argument("task_id", type=int)
    start.add_argument("--at", help="started-at timestamp (default: now)")
    complete = leaf(task, "complete", "Complete an in-progress task", _task_complete)
    complete.add_argument("task_id", type=int)
    complete.add_argument("--actual-minutes", type=int)
    complete.add_argument("--at", help="completed-at timestamp (default: now)")
    cancel = leaf(task, "cancel", "Cancel an open or assigned task", _task_cancel)
    cancel.add_argument("task_id", type=int)


def _register_report(labour_group: Any) -> None:
    report = group(labour_group, "report", "Labour reports")
    cost = leaf(report, "cost", "Shift labour cost by worker", _report_cost)
    cost.add_argument("--since", required=True, help="period start date YYYY-MM-DD")
    cost.add_argument("--until", required=True, help="period end date YYYY-MM-DD")
    throughput = leaf(
        report, "throughput", "Completed tasks, planned vs actual", _report_throughput
    )
    throughput.add_argument("--since", required=True)
    throughput.add_argument("--until", required=True)
    aging = leaf(report, "aging", "Open unassigned tasks by age", _report_aging)
    aging.add_argument("--as-of", help="evaluate as of this timestamp")
