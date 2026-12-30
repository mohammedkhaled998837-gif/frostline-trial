"""CLI group: chamber defrost schedules.

Examples:
    frostline defrost create FZ-01 monday 02:30 45 --note "Coil A"
    frostline defrost create FZ-01 thursday 02:30 45
    frostline defrost list --chamber FZ-01
    frostline defrost show 1
    frostline defrost update 1 --starts-at 03:00 --duration 60
    frostline defrost next FZ-01 --after 2026-12-28T00:00:00Z
    frostline defrost next --after 2026-12-28T00:00:00Z
    frostline defrost check FZ-01 --at 2026-12-28T02:45:00Z
    frostline defrost delete 1

A schedule is one weekly run: weekday, UTC start, duration in
minutes. Enabled runs on one chamber must not overlap anywhere
in the week; ``--disabled`` parks a pattern without deleting it.
``next`` with a chamber shows its first run at or after the
moment; without one it lists every schedule's next run, soonest
first. ``check`` exits 0 while the chamber is cooling and 1
while it is defrosting, so scripts can gate work on it.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import defrost
from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_result, emit_rows, group, leaf

_COLUMNS = ["id", "chamber_code", "day", "starts_at", "ends_at", "duration_minutes", "enabled"]
_RUN_COLUMNS = ["chamber_code", "day", "run_starts_at", "run_ends_at", "duration_minutes"]

_create = result_handler(
    defrost.create_schedule,
    fields=(("note", "note"), ("enabled", "enabled")),
    positional=("chamber", "weekday", "starts_at", "duration"),
)
_list = list_handler(
    defrost.list_schedules,
    _COLUMNS,
    filters=(
        ("chamber_code", "chamber"),
        ("weekday", "weekday"),
        ("enabled", "enabled"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)
_show = result_handler(defrost.get_schedule, positional=("schedule_id",), actor=False)
_update = result_handler(
    defrost.update_schedule,
    fields=(
        ("weekday", "weekday"),
        ("starts_at", "starts_at"),
        ("duration_minutes", "duration"),
        ("note", "note"),
        ("enabled", "enabled"),
    ),
    positional=("schedule_id",),
)
_delete = result_handler(defrost.delete_schedule, positional=("schedule_id",))


def _next(args: argparse.Namespace) -> int:
    if args.chamber is not None:
        return emit_result(args, defrost.next_run(args.conn, args.chamber, args.after))
    rows = defrost.upcoming(args.conn, after=args.after, limit=args.limit)
    return emit_rows(args, rows, _RUN_COLUMNS)


def _check(args: argparse.Namespace) -> int:
    result = defrost.check_defrost(args.conn, args.chamber, args.at)
    emit_result(args, result)
    return 1 if result["defrosting"] else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "defrost", "chamber defrost schedules")
    create = leaf(leaves, "create", "record a weekly defrost run", _create)
    create.add_argument("chamber", help="chamber code, e.g. FZ-01")
    create.add_argument("weekday", help="weekday name or 0-6 (Monday first)")
    create.add_argument("starts_at", help="UTC start time, e.g. 02:30")
    create.add_argument("duration", type=int, help="duration in minutes (1-720)")
    create.add_argument("--note", help="free-text note, e.g. which coil")
    create.add_argument(
        "--disabled", dest="enabled", action="store_false", help="park it: never runs"
    )
    list_leaf = leaf(leaves, "list", "list defrost schedules", _list)
    list_leaf.add_argument("--chamber", help="only this chamber code")
    list_leaf.add_argument("--weekday", help="only this weekday (name or 0-6)")
    enabled = list_leaf.add_mutually_exclusive_group()
    enabled.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    enabled.add_argument("--disabled", dest="enabled", action="store_false")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one defrost schedule", _show)
    show.add_argument("schedule_id", type=int, help="schedule id")
    update = leaf(leaves, "update", "move, resize, reword, enable, or disable", _update)
    update.add_argument("schedule_id", type=int, help="schedule id")
    update.add_argument("--weekday", help="new weekday (name or 0-6)")
    update.add_argument("--starts-at", help="new UTC start time, e.g. 03:00")
    update.add_argument("--duration", type=int, help="new duration in minutes (1-720)")
    update.add_argument("--note", help="replace the note (empty clears it)")
    state = update.add_mutually_exclusive_group()
    state.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    state.add_argument("--disabled", dest="enabled", action="store_false")
    next_leaf = leaf(leaves, "next", "next defrost run(s)", _next)
    next_leaf.add_argument("chamber", nargs="?", help="chamber code (omit for all)")
    next_leaf.add_argument("--after", help="UTC ISO instant (default: now)")
    next_leaf.add_argument("--limit", type=int, default=20, help="all-chambers list size")
    check = leaf(leaves, "check", "is the chamber defrosting? (exit 1 if so)", _check)
    check.add_argument("chamber", help="chamber code, e.g. FZ-01")
    check.add_argument("--at", help="UTC ISO instant (default: now)")
    delete = leaf(leaves, "delete", "delete a defrost schedule", _delete)
    delete.add_argument("schedule_id", type=int, help="schedule id")
