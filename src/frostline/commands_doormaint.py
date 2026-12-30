"""CLI group: planned dock door maintenance windows.

Examples:
    frostline door-maintenance create DOCK-1 2026-12-28T06:00:00Z \
        2026-12-28T18:00:00Z "Leveller overhaul" \
        --contractor "Doorworks Ltd" --work-order WO-1042
    frostline door-maintenance list --door DOCK-1 --status scheduled
    frostline door-maintenance show 1
    frostline door-maintenance update 1 --ends-at 2026-12-28T20:00:00Z
    frostline door-maintenance check DOCK-1 --at 2026-12-28T09:00:00Z
    frostline door-maintenance complete 1
    frostline door-maintenance cancel 1

A scheduled window blocks bookings on its door, like a blackout.
Scheduling over appointments that still hold the door is refused
unless ``--allow-booked`` is given, in which case they are reported
and left alone. ``check`` exits 0 while the door is usable and 1
while it is under maintenance, so scripts can gate work on it.
Completing the work early frees the rest of the window.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import doormaint
from frostline.command_common import (
    APPOINTMENT_CONFLICT_SECTIONS,
    add_allow_booked,
    document_handler,
    register_door_window_list_leaf,
    result_handler,
)
from frostline.command_scaffold import emit_result, group, leaf

_COLUMNS = ["id", "door_code", "starts_at", "ends_at", "work", "contractor", "status"]

_create = document_handler(
    doormaint.create_window,
    fields=(
        ("contractor", "contractor"),
        ("work_order", "work_order"),
        ("allow_booked", "allow_booked"),
    ),
    positional=("door", "starts_at", "ends_at", "work"),
    actor=True,
    exclude=("appointment_conflicts",),
    sections=APPOINTMENT_CONFLICT_SECTIONS,
)
_show = result_handler(doormaint.get_window, positional=("window_id",), actor=False)
_update = document_handler(
    doormaint.update_window,
    fields=(
        ("starts_at", "starts_at"),
        ("ends_at", "ends_at"),
        ("work", "work"),
        ("contractor", "contractor"),
        ("work_order", "work_order"),
        ("allow_booked", "allow_booked"),
    ),
    positional=("window_id",),
    actor=True,
    exclude=("appointment_conflicts",),
    sections=APPOINTMENT_CONFLICT_SECTIONS,
)
_complete = result_handler(doormaint.complete_window, positional=("window_id",))
_cancel = result_handler(doormaint.cancel_window, positional=("window_id",))


def _check(args: argparse.Namespace) -> int:
    result = doormaint.check_maintenance(args.conn, args.door, args.at)
    emit_result(args, result)
    return 1 if result["under_maintenance"] else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "door-maintenance", "planned dock door maintenance windows")
    create = leaf(leaves, "create", "schedule maintenance on a door", _create)
    create.add_argument("door", help="door code, e.g. DOCK-1")
    create.add_argument("starts_at", help="window start, UTC ISO e.g. 2026-12-28T06:00:00Z")
    create.add_argument("ends_at", help="window end, UTC ISO (exclusive)")
    create.add_argument("work", help='the planned work, e.g. "Leveller overhaul"')
    create.add_argument("--contractor", help="who is doing the work")
    create.add_argument("--work-order", help="work-order reference, e.g. WO-1042")
    add_allow_booked(create, "schedule anyway over booked appointments, reporting them")
    register_door_window_list_leaf(
        leaves, "list maintenance windows", doormaint.list_windows, _COLUMNS, doormaint.STATUSES
    )
    show = leaf(leaves, "show", "show one maintenance window", _show)
    show.add_argument("window_id", type=int, help="maintenance window id")
    update = leaf(leaves, "update", "reschedule or reword a scheduled window", _update)
    update.add_argument("window_id", type=int, help="maintenance window id")
    update.add_argument("--starts-at", help="new window start, UTC ISO")
    update.add_argument("--ends-at", help="new window end, UTC ISO (exclusive)")
    update.add_argument("--work", help="replace the work description")
    update.add_argument("--contractor", help="replace the contractor (empty clears)")
    update.add_argument("--work-order", help="replace the work order (empty clears)")
    add_allow_booked(update, "move anyway over booked appointments, reporting them")
    check = leaf(leaves, "check", "is the door under maintenance? (exit 1 if so)", _check)
    check.add_argument("door", help="door code, e.g. DOCK-1")
    check.add_argument("--at", help="UTC ISO instant (default: now)")
    complete = leaf(leaves, "complete", "mark the work done, freeing the door", _complete)
    complete.add_argument("window_id", type=int, help="maintenance window id")
    cancel = leaf(leaves, "cancel", "call the work off, keeping its history", _cancel)
    cancel.add_argument("window_id", type=int, help="maintenance window id")
