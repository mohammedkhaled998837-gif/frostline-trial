"""CLI group: the location quarantine-zone register.

Examples:
    frostline quarantine place A-01-2 "Pest droppings found" \
        --kind pest --review-by 2027-01-15
    frostline quarantine list --status active
    frostline quarantine show 1
    frostline quarantine update 1 --review-by 2027-01-20
    frostline quarantine check A-01-2
    frostline quarantine release 1 --note "Deep cleaned and cleared"

One hold per location is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0 while
the location is clear and 1 while a hold is active, so scripts
can gate stock movement on it. Releasing keeps the row for
history.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import quarantine
from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_result, group, leaf

_COLUMNS = [
    "id",
    "location_code",
    "zone_kind",
    "status",
    "reason",
    "review_by",
    "created_at",
    "created_by",
]

_list = list_handler(
    quarantine.list_holds,
    _COLUMNS,
    filters=(
        ("location_code", "location"),
        ("status", "status"),
        ("zone_kind", "kind"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)
_show = result_handler(quarantine.get_hold, positional=("hold_id",), actor=False)
_release = result_handler(
    quarantine.release_hold,
    fields=(("note", "note"),),
    positional=("hold_id",),
)


def _place(args: argparse.Namespace) -> int:
    result = quarantine.place_hold(
        args.conn,
        args.location,
        args.reason,
        zone_kind=args.kind,
        note=args.note,
        review_by=args.review_by,
        actor=args.actor,
    )
    return emit_result(args, result)


def _update(args: argparse.Namespace) -> int:
    result = quarantine.update_hold(
        args.conn,
        args.hold_id,
        reason=args.reason,
        note=args.note,
        zone_kind=args.kind,
        review_by=args.review_by,
        actor=args.actor,
    )
    return emit_result(args, result)


def _check(args: argparse.Namespace) -> int:
    result = quarantine.check_quarantine(args.conn, args.location)
    emit_result(args, result)
    return 1 if result["quarantined"] else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "quarantine", "location quarantine-zone register")
    place = leaf(leaves, "place", "place a quarantine hold on a location", _place)
    place.add_argument("location", help="location code, e.g. A-01-2")
    place.add_argument("reason", help='why, e.g. "Pest droppings found"')
    place.add_argument(
        "--kind", choices=quarantine.ZONE_KINDS, default="quality", help="kind of zone"
    )
    place.add_argument("--note", help="extra detail kept on the record")
    place.add_argument("--review-by", help="review date, e.g. 2027-01-15")
    list_leaf = leaf(leaves, "list", "list quarantine holds, newest first", _list)
    list_leaf.add_argument("--location", help="only this location code")
    list_leaf.add_argument("--status", choices=quarantine.STATUSES, help="only this status")
    list_leaf.add_argument("--kind", choices=quarantine.ZONE_KINDS, help="only this zone kind")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one quarantine hold", _show)
    show.add_argument("hold_id", type=int, help="quarantine hold id")
    update = leaf(leaves, "update", "reword an active quarantine hold", _update)
    update.add_argument("hold_id", type=int, help="quarantine hold id")
    update.add_argument("--reason", help="replace the reason")
    update.add_argument("--note", help="replace the note (empty clears)")
    update.add_argument("--kind", choices=quarantine.ZONE_KINDS, help="replace the zone kind")
    update.add_argument("--review-by", help="replace the review date (empty clears)")
    check = leaf(leaves, "check", "is the location quarantined? (exit 1 if so)", _check)
    check.add_argument("location", help="location code, e.g. A-01-2")
    release = leaf(leaves, "release", "release a quarantine hold, keeping its history", _release)
    release.add_argument("hold_id", type=int, help="quarantine hold id")
    release.add_argument("--note", help='why it was released, e.g. "Deep cleaned and cleared"')
