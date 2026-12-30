"""CLI group: dock door blackout windows.

Examples:
    frostline blackouts create DOCK-1 2026-12-28T06:00:00Z \
        2026-12-28T18:00:00Z "Seal replacement"
    frostline blackouts list --door DOCK-1
    frostline blackouts show 1
    frostline blackouts update 1 --ends-at 2026-12-28T20:00:00Z
    frostline blackouts check DOCK-1 --at 2026-12-28T09:00:00Z
    frostline blackouts window DOCK-1 2026-12-29T06:00:00Z 2026-12-29T10:00:00Z
    frostline blackouts cancel 1

A blackout records a window when a door must not be booked.
Creating one over appointments that still hold the door is refused
unless ``--allow-booked`` is given, in which case they are reported
and left alone. ``check`` exits 0 while the door is usable and 1
while it is blacked out; ``window`` exits 0 when a proposed window
fits and 1 when it clashes, so scripts can gate work on both.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import blackout
from frostline.command_common import (
    APPOINTMENT_CONFLICT_SECTIONS,
    add_allow_booked,
    document_handler,
    register_door_window_list_leaf,
    result_handler,
)
from frostline.command_scaffold import emit_result, group, leaf

_COLUMNS = ["id", "door_code", "starts_at", "ends_at", "reason", "status"]

_create = document_handler(
    blackout.create_blackout,
    fields=(("allow_booked", "allow_booked"),),
    positional=("door", "starts_at", "ends_at", "reason"),
    actor=True,
    exclude=("appointment_conflicts",),
    sections=APPOINTMENT_CONFLICT_SECTIONS,
)
_show = result_handler(blackout.get_blackout, positional=("blackout_id",), actor=False)
_update = document_handler(
    blackout.update_blackout,
    fields=(
        ("starts_at", "starts_at"),
        ("ends_at", "ends_at"),
        ("reason", "reason"),
        ("allow_booked", "allow_booked"),
    ),
    positional=("blackout_id",),
    actor=True,
    exclude=("appointment_conflicts",),
    sections=APPOINTMENT_CONFLICT_SECTIONS,
)
_cancel = result_handler(blackout.cancel_blackout, positional=("blackout_id",))


def _check(args: argparse.Namespace) -> int:
    result = blackout.check_blackout(args.conn, args.door, args.at)
    emit_result(args, result)
    return 1 if result["blacked_out"] else 0


def _window(args: argparse.Namespace) -> int:
    result = blackout.check_window(args.conn, args.door, args.starts_at, args.ends_at)
    emit_result(args, result)
    return 0 if result["available"] else 1


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "blackouts", "dock door blackout windows")
    create = leaf(leaves, "create", "record a blackout window on a door", _create)
    create.add_argument("door", help="door code, e.g. DOCK-1")
    create.add_argument("starts_at", help="window start, UTC ISO e.g. 2026-12-28T06:00:00Z")
    create.add_argument("ends_at", help="window end, UTC ISO (exclusive)")
    create.add_argument("reason", help='why the door is out, e.g. "Seal replacement"')
    add_allow_booked(create, "record anyway over booked appointments, reporting them")
    register_door_window_list_leaf(
        leaves, "list blackout windows", blackout.list_blackouts, _COLUMNS, blackout.STATUSES
    )
    show = leaf(leaves, "show", "show one blackout window", _show)
    show.add_argument("blackout_id", type=int, help="blackout id")
    update = leaf(leaves, "update", "move or reword an active blackout", _update)
    update.add_argument("blackout_id", type=int, help="blackout id")
    update.add_argument("--starts-at", help="new window start, UTC ISO")
    update.add_argument("--ends-at", help="new window end, UTC ISO (exclusive)")
    update.add_argument("--reason", help="replace the reason")
    add_allow_booked(update, "move anyway over booked appointments, reporting them")
    check = leaf(leaves, "check", "is the door blacked out? (exit 1 if so)", _check)
    check.add_argument("door", help="door code, e.g. DOCK-1")
    check.add_argument("--at", help="UTC ISO instant (default: now)")
    window = leaf(leaves, "window", "would a window fit the door? (exit 1 if not)", _window)
    window.add_argument("door", help="door code, e.g. DOCK-1")
    window.add_argument("starts_at", help="proposed start, UTC ISO")
    window.add_argument("ends_at", help="proposed end, UTC ISO (exclusive)")
    cancel = leaf(leaves, "cancel", "cancel a blackout, keeping its history", _cancel)
    cancel.add_argument("blackout_id", type=int, help="blackout id")
