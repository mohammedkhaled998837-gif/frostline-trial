"""Shared registration for the single-active-hold CLI groups.

The chamber access-hold and supplier quality-hold registers expose
the same six operator leaves over their hold services:
place / list / show / update / check / release, with the same
category, severity, note, and review-by options, and ``check``
exiting 1 while a hold is active so scripts can gate on it. The
registration and handlers live here once; each command module
supplies its service functions, key argument, choices, and the
help text that names its own register. Groups with a different
shape (credit holds, quarantine) keep their own registration.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any

from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_result, group, leaf


def register_hold_group(
    subparsers: Any,
    *,
    group_name: str,
    group_help: str,
    key: str,
    key_help: str,
    code_column: str,
    place_hold: Any,
    list_holds: Any,
    get_hold: Any,
    update_hold: Any,
    release_hold: Any,
    check_hold: Any,
    categories: Sequence[str],
    severities: Sequence[str],
    statuses: Sequence[str],
    default_category: str,
    place_help: str,
    reason_help: str,
    list_help: str,
    list_key_help: str,
    show_help: str,
    hold_id_help: str,
    update_help: str,
    check_help: str,
    release_help: str,
    release_note_help: str,
) -> None:
    """Register one hold register's six leaves on ``subparsers``.

    ``key`` names the positional argument carrying the held
    record's code (``chamber`` / ``supplier``) and ``code_column``
    the service keyword and list column for that code
    (``chamber_code`` / ``supplier_code``); the remaining
    parameters are the service functions, choice tuples, and help
    strings that differ between registers.
    """
    columns = [
        "id",
        code_column,
        "category",
        "severity",
        "status",
        "reason",
        "review_by",
        "created_at",
        "created_by",
    ]
    list_leaf_handler = list_handler(
        list_holds,
        columns,
        filters=(
            (code_column, key),
            ("status", "status"),
            ("category", "category"),
            ("severity", "severity"),
            ("limit", "limit"),
            ("offset", "offset"),
        ),
    )
    show_handler = result_handler(get_hold, positional=("hold_id",), actor=False)
    release_handler = result_handler(
        release_hold,
        fields=(("note", "note"),),
        positional=("hold_id",),
    )

    def place(args: argparse.Namespace) -> int:
        result = place_hold(
            args.conn,
            getattr(args, key),
            args.reason,
            category=args.category,
            severity=args.severity,
            note=args.note,
            review_by=args.review_by,
            actor=args.actor,
        )
        return emit_result(args, result)

    def update(args: argparse.Namespace) -> int:
        result = update_hold(
            args.conn,
            args.hold_id,
            reason=args.reason,
            note=args.note,
            category=args.category,
            severity=args.severity,
            review_by=args.review_by,
            actor=args.actor,
        )
        return emit_result(args, result)

    def check(args: argparse.Namespace) -> int:
        result = check_hold(args.conn, getattr(args, key))
        emit_result(args, result)
        return 1 if result["on_hold"] else 0

    leaves = group(subparsers, group_name, group_help)
    place_leaf = leaf(leaves, "place", place_help, place)
    place_leaf.add_argument(key, help=key_help)
    place_leaf.add_argument("reason", help=reason_help)
    place_leaf.add_argument(
        "--category",
        choices=categories,
        default=default_category,
        help="kind of finding",
    )
    place_leaf.add_argument(
        "--severity",
        choices=severities,
        required=True,
        help="site-defined severity of the finding (no default; state it)",
    )
    place_leaf.add_argument("--note", help="extra detail kept on the record")
    place_leaf.add_argument("--review-by", help="review date, e.g. 2027-01-15")
    list_leaf = leaf(leaves, "list", list_help, list_leaf_handler)
    list_leaf.add_argument(f"--{key}", help=list_key_help)
    list_leaf.add_argument("--status", choices=statuses, help="only this status")
    list_leaf.add_argument("--category", choices=categories, help="only this category")
    list_leaf.add_argument("--severity", choices=severities, help="only this severity")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show_leaf = leaf(leaves, "show", show_help, show_handler)
    show_leaf.add_argument("hold_id", type=int, help=hold_id_help)
    update_leaf = leaf(leaves, "update", update_help, update)
    update_leaf.add_argument("hold_id", type=int, help=hold_id_help)
    update_leaf.add_argument("--reason", help="replace the reason")
    update_leaf.add_argument("--note", help="replace the note (empty clears)")
    update_leaf.add_argument("--category", choices=categories, help="replace the category")
    update_leaf.add_argument("--severity", choices=severities, help="replace the severity")
    update_leaf.add_argument("--review-by", help="replace the review date (empty clears)")
    check_leaf = leaf(leaves, "check", check_help, check)
    check_leaf.add_argument(key, help=key_help)
    release_leaf = leaf(leaves, "release", release_help, release_handler)
    release_leaf.add_argument("hold_id", type=int, help=hold_id_help)
    release_leaf.add_argument("--note", help=release_note_help)
