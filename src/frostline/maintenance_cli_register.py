"""CLI registration for the maintenance group leaves.

Split from :mod:`frostline.commands_maintenance` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import maintenance, maintenance_work
from frostline.command_common import group, leaf
from frostline.commands_maintenance import (
    _calibration_due,
    _calibration_record,
    _downtime_end,
    _downtime_list,
    _downtime_log,
    _equipment_add,
    _equipment_list,
    _equipment_show,
    _equipment_status,
    _plan_add,
    _plan_complete,
    _plan_due,
    _plan_list,
    _plan_show,
    _plan_status,
    _report_cost,
    _report_downtime,
    _report_summary,
    _work_cancel,
    _work_complete,
    _work_create,
    _work_list,
    _work_show,
    _work_start,
)


def _register_equipment(leaves: Any) -> None:
    sub = group(leaves, "equipment", "equipment registry")
    add = leaf(sub, "add", "register equipment", _equipment_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--kind", required=True, choices=maintenance.EQUIPMENT_KINDS)
    add.add_argument("--chamber")
    add.add_argument("--site")
    add.add_argument("--manufacturer", default="")
    add.add_argument("--model", default="")
    add.add_argument("--serial", default="")
    add.add_argument("--installed-on")
    add.add_argument("--warranty-until")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list equipment", _equipment_list)
    listing.add_argument("--kind", choices=maintenance.EQUIPMENT_KINDS)
    listing.add_argument("--status", choices=maintenance.EQUIPMENT_STATUSES)
    listing.add_argument("--chamber")
    listing.add_argument("--site")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(sub, "show", "show equipment", _equipment_show)
    show.add_argument("code")
    status = leaf(sub, "status", "change equipment status", _equipment_status)
    status.add_argument("code")
    status.add_argument("status", choices=maintenance.EQUIPMENT_STATUSES)


def _register_plans(leaves: Any) -> None:
    sub = group(leaves, "plan", "preventive maintenance plans")
    add = leaf(sub, "add", "create a preventive plan", _plan_add)
    add.add_argument("code")
    add.add_argument("equipment")
    add.add_argument("title")
    add.add_argument("--interval-days", type=int, required=True)
    add.add_argument("--checklist", default="")
    add.add_argument("--first-due")
    add.add_argument("--last-done")
    listing = leaf(sub, "list", "list plans", _plan_list)
    listing.add_argument("--equipment")
    listing.add_argument("--status", choices=maintenance.PLAN_STATUSES)
    listing.add_argument("--as-of")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(sub, "show", "show a plan", _plan_show)
    show.add_argument("code")
    show.add_argument("--as-of")
    due = leaf(sub, "due", "plans due soon or overdue", _plan_due)
    due.add_argument("--within-days", type=int, default=30)
    due.add_argument("--as-of")
    status = leaf(sub, "status", "pause, resume, or retire a plan", _plan_status)
    status.add_argument("code")
    status.add_argument("status", choices=maintenance.PLAN_STATUSES)
    complete = leaf(sub, "complete", "record a plan done", _plan_complete)
    complete.add_argument("code")
    complete.add_argument("--done-on")


def _register_work(leaves: Any) -> None:
    sub = group(leaves, "work", "work orders")
    create = leaf(sub, "create", "raise a work order", _work_create)
    create.add_argument("title")
    create.add_argument("--equipment")
    create.add_argument("--plan")
    create.add_argument("--chamber")
    create.add_argument("--description", default="")
    create.add_argument("--priority", default="normal", choices=maintenance_work.WORK_PRIORITIES)
    create.add_argument("--assignee", default="")
    create.add_argument("--scheduled-for")
    listing = leaf(sub, "list", "list work orders", _work_list)
    listing.add_argument("--status", choices=maintenance_work.WORK_STATUSES)
    listing.add_argument("--equipment")
    listing.add_argument("--open", action="store_true", help="only open/in-progress")
    listing.add_argument("--as-of")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(sub, "show", "show a work order", _work_show)
    show.add_argument("number")
    show.add_argument("--as-of")
    start = leaf(sub, "start", "start a work order", _work_start)
    start.add_argument("number")
    start.add_argument("--assignee")
    complete = leaf(sub, "complete", "complete a work order", _work_complete)
    complete.add_argument("number")
    complete.add_argument("--cost-cents", type=int, default=0)
    complete.add_argument("--downtime-minutes", type=int, default=0)
    complete.add_argument("--note", default="")
    complete.add_argument("--completed-at")
    complete.add_argument(
        "--complete-plan", action="store_true", help="also complete the linked preventive plan"
    )
    cancel = leaf(sub, "cancel", "cancel a work order", _work_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")


def _register_downtime(leaves: Any) -> None:
    sub = group(leaves, "downtime", "downtime log")
    log = leaf(sub, "log", "log downtime", _downtime_log)
    log.add_argument("--reason", required=True)
    log.add_argument("--equipment")
    log.add_argument("--chamber")
    log.add_argument("--work-order")
    log.add_argument("--started-at")
    log.add_argument("--ended-at")
    end = leaf(sub, "end", "end an open downtime", _downtime_end)
    end.add_argument("id", type=int)
    end.add_argument("--ended-at")
    listing = leaf(sub, "list", "list downtime", _downtime_list)
    listing.add_argument("--chamber")
    listing.add_argument("--equipment")
    listing.add_argument("--open", action="store_true", help="only ongoing outages")
    listing.add_argument("--limit", type=int, default=100)


def _register_calibration_and_reports(leaves: Any) -> None:
    sub = group(leaves, "calibration", "sensor calibration")
    due = leaf(sub, "due", "sensors due for calibration", _calibration_due)
    due.add_argument("--within-days", type=int, default=30)
    due.add_argument("--as-of")
    record = leaf(sub, "record", "record a calibration", _calibration_record)
    record.add_argument("sensor")
    record.add_argument("--calibrated-at")
    record.add_argument(
        "--due-at",
        help="next calibration due time, ISO 8601 UTC; state this or "
        "--interval-days (one is required, no default)",
    )
    record.add_argument(
        "--interval-days",
        type=int,
        help="days until next calibration, from the manufacturer guidance "
        "or site HACCP plan; state this or --due-at (one is required, no default)",
    )
    record.add_argument("--certificate", default="")
    record.add_argument("--note", default="")

    sub = group(leaves, "report", "maintenance reports")
    summary = leaf(sub, "summary", "plant summary", _report_summary)
    summary.add_argument("--as-of")
    summary.add_argument("--within-days", type=int, default=30)
    downtime = leaf(sub, "downtime", "downtime by chamber", _report_downtime)
    downtime.add_argument("--since")
    downtime.add_argument("--until")
    cost = leaf(sub, "cost", "cost by equipment", _report_cost)
    cost.add_argument("--since")
    cost.add_argument("--until")
