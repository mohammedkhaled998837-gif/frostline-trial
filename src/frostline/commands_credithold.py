"""CLI group: the customer credit-hold register.

Examples:
    frostline credit-holds place ACME "Invoices 60 days overdue" \
        --note "Chased twice" --exposure 12500.00
    frostline credit-holds list --status active
    frostline credit-holds show 1
    frostline credit-holds update 1 --exposure 9000
    frostline credit-holds check ACME
    frostline credit-holds release 1 --note "Paid in full"

One hold per customer is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0 while
the customer may order on credit and 1 while a hold is active, so
scripts can gate work on it. Releasing keeps the row for history.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import credithold
from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_result, group, leaf
from frostline.money import parse_cents

_COLUMNS = ["id", "customer_code", "status", "reason", "exposure", "created_at", "created_by"]

_list = list_handler(
    credithold.list_holds,
    _COLUMNS,
    filters=(
        ("customer_code", "customer"),
        ("status", "status"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)
_show = result_handler(credithold.get_hold, positional=("hold_id",), actor=False)
_release = result_handler(
    credithold.release_hold,
    fields=(("note", "note"),),
    positional=("hold_id",),
)


def _place(args: argparse.Namespace) -> int:
    result = credithold.place_hold(
        args.conn,
        args.customer,
        args.reason,
        note=args.note,
        exposure_cents=(
            parse_cents(args.exposure, field="exposure") if args.exposure is not None else 0
        ),
        actor=args.actor,
    )
    return emit_result(args, result)


def _update(args: argparse.Namespace) -> int:
    result = credithold.update_hold(
        args.conn,
        args.hold_id,
        reason=args.reason,
        note=args.note,
        exposure_cents=(
            parse_cents(args.exposure, field="exposure") if args.exposure is not None else None
        ),
        actor=args.actor,
    )
    return emit_result(args, result)


def _check(args: argparse.Namespace) -> int:
    result = credithold.check_credit_hold(args.conn, args.customer)
    emit_result(args, result)
    return 1 if result["on_hold"] else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "credit-holds", "customer credit-hold register")
    place = leaf(leaves, "place", "place a credit hold on a customer", _place)
    place.add_argument("customer", help="customer code, e.g. ACME")
    place.add_argument("reason", help='why, e.g. "Invoices 60 days overdue"')
    place.add_argument("--note", help="extra detail kept on the record")
    place.add_argument("--exposure", help="amount at risk, e.g. 12500.00")
    list_leaf = leaf(leaves, "list", "list credit holds, newest first", _list)
    list_leaf.add_argument("--customer", help="only this customer code")
    list_leaf.add_argument("--status", choices=credithold.STATUSES, help="only this status")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one credit hold", _show)
    show.add_argument("hold_id", type=int, help="credit hold id")
    update = leaf(leaves, "update", "reword an active credit hold", _update)
    update.add_argument("hold_id", type=int, help="credit hold id")
    update.add_argument("--reason", help="replace the reason")
    update.add_argument("--note", help="replace the note (empty clears)")
    update.add_argument("--exposure", help="replace the amount at risk, e.g. 9000")
    check = leaf(leaves, "check", "is the customer on credit hold? (exit 1 if so)", _check)
    check.add_argument("customer", help="customer code, e.g. ACME")
    release = leaf(leaves, "release", "release a credit hold, keeping its history", _release)
    release.add_argument("hold_id", type=int, help="credit hold id")
    release.add_argument("--note", help='why it was released, e.g. "Paid in full"')
