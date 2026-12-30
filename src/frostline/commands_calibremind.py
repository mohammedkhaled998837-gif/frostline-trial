"""CLI group: sensor calibration reminder rules.

Examples:
    frostline calibration-reminders create TEMPERATURE 180 --warn-before 30
    frostline calibration-reminders create HUMIDITY 90 --warn-before 14
    frostline calibration-reminders assign TEMP-01 TEMPERATURE
    frostline calibration-reminders list
    frostline calibration-reminders update TEMPERATURE --interval 365
    frostline calibration-reminders due --at 2026-12-28T00:00:00Z
    frostline calibration-reminders unassign TEMP-01
    frostline calibration-reminders delete HUMIDITY

A rule pins one sensor type to a calibration interval and a
warning window; an assignment says which type one sensor is.
``due`` lists assigned sensors overdue or inside their warning
window, most urgent first, and exits 1 while any is overdue so
scripts can gate on it.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import calibremind
from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_rows, group, leaf

_RULE_COLUMNS = ["sensor_type", "interval_days", "warn_before_days", "enabled", "note"]
_ASSIGNMENT_COLUMNS = ["sensor_code", "sensor_type"]
_DUE_COLUMNS = [
    "sensor_code",
    "sensor_type",
    "due_at",
    "days_until_due",
    "overdue",
    "never_calibrated",
]

_create = result_handler(
    calibremind.create_rule,
    fields=(
        ("warn_before_days", "warn_before"),
        ("note", "note"),
        ("enabled", "enabled"),
    ),
    positional=("sensor_type", "interval_days"),
)
_list = list_handler(
    calibremind.list_rules,
    _RULE_COLUMNS,
    filters=(("enabled", "enabled"), ("limit", "limit"), ("offset", "offset")),
)
_show = result_handler(calibremind.get_rule, positional=("sensor_type",), actor=False)
_update = result_handler(
    calibremind.update_rule,
    fields=(
        ("interval_days", "interval"),
        ("warn_before_days", "warn_before"),
        ("note", "note"),
        ("enabled", "enabled"),
    ),
    positional=("sensor_type",),
)
_delete = result_handler(calibremind.delete_rule, positional=("sensor_type",))
_assign = result_handler(calibremind.assign_sensor, positional=("sensor_code", "sensor_type"))
_unassign = result_handler(calibremind.unassign_sensor, positional=("sensor_code",))
_assignments = list_handler(
    calibremind.list_assignments,
    _ASSIGNMENT_COLUMNS,
    filters=(("sensor_type", "sensor_type"), ("limit", "limit"), ("offset", "offset")),
)


def _due(args: argparse.Namespace) -> int:
    rows = calibremind.due_list(args.conn, at=args.at, horizon_days=args.horizon, limit=args.limit)
    emit_rows(args, rows, _DUE_COLUMNS)
    return 1 if any(row["overdue"] for row in rows) else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "calibration-reminders", "sensor calibration reminder rules")
    create = leaf(leaves, "create", "record a rule for one sensor type", _create)
    create.add_argument("sensor_type", help="sensor type, e.g. TEMPERATURE")
    create.add_argument("interval_days", type=int, help="days between calibrations (1-3650)")
    create.add_argument("--warn-before", type=int, default=30, help="warning window in days")
    create.add_argument("--note", help="free-text note")
    create.add_argument(
        "--disabled", dest="enabled", action="store_false", help="park it: reminds nobody"
    )
    list_leaf = leaf(leaves, "list", "list reminder rules", _list)
    enabled = list_leaf.add_mutually_exclusive_group()
    enabled.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    enabled.add_argument("--disabled", dest="enabled", action="store_false")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one reminder rule", _show)
    show.add_argument("sensor_type", help="sensor type, e.g. TEMPERATURE")
    update = leaf(leaves, "update", "change interval, warning window, note, or state", _update)
    update.add_argument("sensor_type", help="sensor type, e.g. TEMPERATURE")
    update.add_argument("--interval", type=int, help="new interval in days (1-3650)")
    update.add_argument("--warn-before", type=int, help="new warning window in days")
    update.add_argument("--note", help="replace the note (empty clears it)")
    state = update.add_mutually_exclusive_group()
    state.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    state.add_argument("--disabled", dest="enabled", action="store_false")
    delete = leaf(leaves, "delete", "delete a rule (unassign its sensors first)", _delete)
    delete.add_argument("sensor_type", help="sensor type, e.g. TEMPERATURE")
    assign = leaf(leaves, "assign", "say which type one sensor is", _assign)
    assign.add_argument("sensor_code", help="sensor code, e.g. TEMP-01")
    assign.add_argument("sensor_type", help="sensor type, e.g. TEMPERATURE")
    unassign = leaf(leaves, "unassign", "remove a sensor's assignment", _unassign)
    unassign.add_argument("sensor_code", help="sensor code, e.g. TEMP-01")
    assignments = leaf(leaves, "assignments", "list sensor assignments", _assignments)
    assignments.add_argument("--sensor-type", help="only this sensor type")
    assignments.add_argument("--limit", type=int, default=200)
    assignments.add_argument("--offset", type=int, default=0)
    due = leaf(leaves, "due", "sensors due or in their warning window (exit 1 if overdue)", _due)
    due.add_argument("--at", help="UTC ISO instant (default: now)")
    due.add_argument("--horizon", type=int, help="days ahead to look (default: each rule's window)")
    due.add_argument("--limit", type=int, default=200)
