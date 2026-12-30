"""CLI group: waves (picking waves over member orders).

Examples:
    frostline waves create --zone freezer --chamber FZ-01
    frostline waves add WAVE-2026-0001 ORD-1001
    frostline waves add WAVE-2026-0001 ORD-1002
    frostline waves release WAVE-2026-0001
    frostline waves pick-list WAVE-2026-0001
    frostline waves pick WAVE-2026-0001 12 --qty 5
    frostline waves short-pick WAVE-2026-0001 13 --picked-qty 2 \\
        --reason "two cases crushed"
    frostline waves complete WAVE-2026-0001
    frostline waves report progress
    frostline waves report locations WAVE-2026-0001
    frostline waves report aging
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import waves
from frostline.command_common import emit_document, emit_result, emit_rows, group, leaf

WAVE_COLUMNS = [
    "number",
    "status",
    "zone",
    "chamber_code",
    "member_rows",
    "done_rows",
    "created_at",
]
MEMBER_COLUMNS = [
    "order_reference",
    "customer_code",
    "status",
    "order_status",
    "qty_ordered",
    "qty_reserved",
    "qty_picked",
    "failure_reason",
]
STOP_COLUMNS = ["location_code", "chamber_code", "aisle", "rack", "level", "total_units"]
LINE_COLUMNS = [
    "allocation_id",
    "order_reference",
    "sku",
    "lot_code",
    "expiry_date",
    "qty_units",
]


def _emit_wave(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    return emit_document(
        args,
        payload,
        exclude=("orders", "release_outcomes"),
        sections=(
            ("Orders", "orders", MEMBER_COLUMNS),
            ("Release outcomes", "release_outcomes", ["order", "outcome", "qty_short", "reason"]),
        ),
    )


def _create(args: argparse.Namespace) -> int:
    return _emit_wave(
        args,
        waves.create_wave(
            args.conn,
            zone=args.zone,
            chamber_code=args.chamber,
            note=args.note,
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    rows = waves.list_waves(args.conn, status=args.status, limit=args.limit)
    return emit_rows(args, rows, WAVE_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    return _emit_wave(args, waves.get_wave(args.conn, args.number))


def _add(args: argparse.Namespace) -> int:
    return _emit_wave(args, waves.add_order(args.conn, args.number, args.order, actor=args.actor))


def _remove(args: argparse.Namespace) -> int:
    return _emit_wave(
        args,
        waves.remove_order(
            args.conn, args.number, args.order, reason=args.reason, actor=args.actor
        ),
    )


def _release(args: argparse.Namespace) -> int:
    return _emit_wave(
        args,
        waves.release_wave(
            args.conn,
            args.number,
            override_credit=args.override_credit,
            planned_minutes=args.planned_minutes,
            actor=args.actor,
        ),
    )


def _pick_list(args: argparse.Namespace) -> int:
    payload = waves.pick_list(args.conn, args.number)
    if args.json:
        return emit_result(args, payload)
    lines = [
        {**line, "location_code": stop["location_code"]}
        for stop in payload["stops"]
        for line in stop["lines"]
    ]
    return emit_rows(args, lines, ["location_code", *LINE_COLUMNS])


def _pick(args: argparse.Namespace) -> int:
    return _emit_wave(
        args,
        waves.pick(
            args.conn,
            args.number,
            allocation_id=args.allocation_id,
            qty=args.qty,
            actor=args.actor,
        ),
    )


def _short_pick(args: argparse.Namespace) -> int:
    return _emit_wave(
        args,
        waves.short_pick(
            args.conn,
            args.number,
            allocation_id=args.allocation_id,
            picked_qty=args.picked_qty,
            reason=args.reason,
            actor=args.actor,
        ),
    )


def _complete(args: argparse.Namespace) -> int:
    return _emit_wave(args, waves.complete_wave(args.conn, args.number, actor=args.actor))


def _cancel(args: argparse.Namespace) -> int:
    return _emit_wave(
        args, waves.cancel_wave(args.conn, args.number, reason=args.reason, actor=args.actor)
    )


from frostline.waves_cli_reports import (  # noqa: E402
    AGING_COLUMNS,  # noqa: F401
    LOCATION_COLUMNS,  # noqa: F401
    PROGRESS_COLUMNS,  # noqa: F401
    _register_report,
    _report_aging,  # noqa: F401
    _report_locations,  # noqa: F401
    _report_progress,  # noqa: F401
)


def register(subparsers: Any) -> None:
    waves_group = group(subparsers, "waves", "Picking waves over member orders")

    create = leaf(waves_group, "create", "Open a planned picking wave", _create)
    create.add_argument("--zone", help="planning zone tag, e.g. freezer")
    create.add_argument("--chamber", help="chamber code the wave is planned for")
    create.add_argument("--note")

    listing = leaf(waves_group, "list", "List picking waves", _list)
    listing.add_argument("--status", choices=waves.WAVE_STATUSES)
    listing.add_argument("--limit", type=int, default=100)

    show = leaf(waves_group, "show", "Show one wave and its orders", _show)
    show.add_argument("number")

    add = leaf(waves_group, "add", "Add a draft or confirmed order to a wave", _add)
    add.add_argument("number")
    add.add_argument("order")

    remove = leaf(waves_group, "remove", "Remove an order from a wave", _remove)
    remove.add_argument("number")
    remove.add_argument("order")
    remove.add_argument("--reason")

    release = leaf(waves_group, "release", "Reserve every member order", _release)
    release.add_argument("number")
    release.add_argument(
        "--override-credit", action="store_true", help="confirm past credit limits"
    )
    release.add_argument("--planned-minutes", type=int, help="labour task estimate for the walk")

    pick_list = leaf(waves_group, "pick-list", "Merged pick list in walk order", _pick_list)
    pick_list.add_argument("number")

    pick = leaf(waves_group, "pick", "Pick one reserved allocation", _pick)
    pick.add_argument("number")
    pick.add_argument("allocation_id", type=int)
    pick.add_argument("--qty", type=int, help="partial quantity (default: all reserved)")

    short = leaf(waves_group, "short-pick", "Record a short pick with a reason", _short_pick)
    short.add_argument("number")
    short.add_argument("allocation_id", type=int)
    short.add_argument("--picked-qty", type=int, required=True)
    short.add_argument("--reason", required=True)

    complete = leaf(waves_group, "complete", "Complete a finished wave", _complete)
    complete.add_argument("number")

    cancel = leaf(waves_group, "cancel", "Cancel a wave, orders untouched", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason")

    _register_report(waves_group)
