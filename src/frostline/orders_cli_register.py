"""Order report handlers and CLI registration for the order group leaves.

Split from :mod:`frostline.commands_orders` (which owns the remaining
leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import orders, orders_reports
from frostline.argsutil import add_pagination
from frostline.command_common import leaf
from frostline.commands_orders import (
    _add_line,
    _cancel,
    _confirm,
    _create,
    _deliver,
    _list,
    _pack,
    _pick,
    _pick_list,
    _ship,
    _short_pick,
    _show,
    _start_picking,
    _update,
)
from frostline.render import emit, print_table


def _overdue(args: argparse.Namespace) -> int:
    rows = orders_reports.overdue_orders(args.conn, as_of=args.as_of, customer_code=args.customer)
    if args.json:
        emit(rows, as_json=True)
    else:
        print_table(
            ["Reference", "Customer", "Status", "Ship by", "Hours overdue", "Ordered", "Picked"],
            [
                [
                    row["reference"],
                    row["customer_code"],
                    row["status"],
                    row["requested_ship_at"],
                    row["hours_overdue"],
                    row["qty_ordered"],
                    row["qty_picked"],
                ]
                for row in rows
            ],
        )
    return 0


def _fill_rate(args: argparse.Namespace) -> int:
    rows = orders_reports.fill_rate(
        args.conn,
        customer_code=args.customer,
        period_start=args.period_from,
        period_end=args.period_to,
    )
    if args.json:
        emit(rows, as_json=True)
    else:
        print_table(
            ["Customer", "Orders", "Ordered", "Shipped", "Short", "Fill %"],
            [
                [
                    row["customer_code"],
                    row["order_count"],
                    row["qty_ordered"],
                    row["qty_shipped"],
                    row["qty_short"],
                    row["fill_rate_pct"] if row["fill_rate_pct"] is not None else "-",
                ]
                for row in rows
            ],
        )
    return 0


def _register_draft(commands: argparse._SubParsersAction[Any]) -> None:
    create = leaf(commands, "create", "create a draft order", _create)
    create.add_argument("reference")
    create.add_argument("--customer", required=True, help="customer code")
    create.add_argument("--ship-at", help="requested ship time (ISO 8601 or date)")
    create.add_argument("--carrier")
    create.add_argument("--priority", type=int, default=0, help="higher ships first")
    create.add_argument("--note")
    create.add_argument("--line", action="append", metavar="SKU:QTY", help="order line; repeatable")

    add_line = leaf(commands, "add-line", "add units to a draft order", _add_line)
    add_line.add_argument("reference")
    add_line.add_argument("sku")
    add_line.add_argument("qty", type=int)

    update = leaf(commands, "update", "adjust scheduling fields", _update)
    update.add_argument("reference")
    update.add_argument("--ship-at")
    update.add_argument("--carrier")
    update.add_argument("--priority", type=int)
    update.add_argument("--note")

    listing = leaf(commands, "list", "list orders by priority", _list)
    listing.add_argument("--customer", help="customer code")
    listing.add_argument("--status", choices=orders.ORDER_STATUSES)
    listing.add_argument("--ship-from", help="requested ship time from")
    listing.add_argument("--ship-to", help="requested ship time to")
    add_pagination(listing)

    show = leaf(commands, "show", "show one order in detail", _show)
    show.add_argument("reference")

    confirm = leaf(commands, "confirm", "allocate stock FEFO and confirm", _confirm)
    confirm.add_argument("reference")
    confirm.add_argument(
        "--partial",
        action="store_true",
        help="reserve what exists and report shortfalls instead of failing",
    )
    confirm.add_argument(
        "--override-credit",
        action="store_true",
        help="confirm despite the customer being over their credit limit",
    )
    confirm.add_argument("--as-of", help="judge lot expiry against this date")


def _register_fulfilment(commands: argparse._SubParsersAction[Any]) -> None:
    start = leaf(commands, "start-picking", "move confirmed order to picking", _start_picking)
    start.add_argument("reference")

    pick_list = leaf(commands, "pick-list", "allocations in walk order", _pick_list)
    pick_list.add_argument("reference")

    pick = leaf(commands, "pick", "pick a reserved allocation", _pick)
    pick.add_argument("reference")
    pick.add_argument("allocation_id", type=int)
    pick.add_argument("--qty", type=int, help="partial quantity (default: all)")

    short_pick = leaf(
        commands, "short-pick", "report a slot holding less than reserved", _short_pick
    )
    short_pick.add_argument("reference")
    short_pick.add_argument("allocation_id", type=int)
    short_pick.add_argument("picked_qty", type=int, help="good units actually picked")
    short_pick.add_argument("--reason", required=True)

    pack = leaf(commands, "pack", "pack a fully picked order", _pack)
    pack.add_argument("reference")
    pack.add_argument("--allow-short", action="store_true", help="short-close short lines")
    pack.add_argument("--note", help="required when short-closing")

    ship = leaf(commands, "ship", "ship a packed order", _ship)
    ship.add_argument("reference")
    ship.add_argument("--carrier")
    ship.add_argument("--tracking")
    ship.add_argument("--shipped-at", help="ship time (ISO 8601 or date)")

    deliver = leaf(commands, "deliver", "mark a shipped order delivered", _deliver)
    deliver.add_argument("reference")

    cancel = leaf(commands, "cancel", "cancel and restore stock", _cancel)
    cancel.add_argument("reference")
    cancel.add_argument("--reason")


def _register_reports(commands: argparse._SubParsersAction[Any]) -> None:
    overdue = leaf(commands, "overdue", "orders past requested ship time", _overdue)
    overdue.add_argument("--as-of", help="judge overdue against this time")
    overdue.add_argument("--customer", help="customer code")

    fill = leaf(commands, "fill-rate", "ordered vs shipped per customer", _fill_rate)
    fill.add_argument("--customer", help="customer code")
    fill.add_argument("--from", dest="period_from", help="shipped on/after (date)")
    fill.add_argument("--to", dest="period_to", help="shipped on/before (date)")
