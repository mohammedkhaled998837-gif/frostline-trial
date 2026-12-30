"""CLI commands for outbound orders (``frostline order ...``)."""

from __future__ import annotations

import argparse
from datetime import date
from typing import Any

from frostline import orders, orders_fulfilment, orders_reports
from frostline.command_common import group
from frostline.errors import ValidationError
from frostline.render import emit, print_table
from frostline.timeutil import parse_date


def _print_order(detail: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        emit(detail, as_json=True)
        return
    print(
        f"Order {detail['reference']}  [{detail['status']}]  "
        f"customer {detail['customer_code']} ({detail['customer_name']})"
    )
    if detail.get("requested_ship_at"):
        print(f"Requested ship: {detail['requested_ship_at']}")
    if detail.get("shipped_at"):
        print(
            f"Shipped: {detail['shipped_at']}  carrier {detail['carrier'] or '-'}  "
            f"tracking {detail['tracking'] or '-'}"
        )
    print(
        f"Units: ordered {detail['qty_ordered']}  picked {detail['qty_picked']} "
        f"({detail['picked_pct']}%)  shipped {detail['qty_shipped']} "
        f"({detail['shipped_pct']}%)"
    )
    if detail.get("shortfalls"):
        for short in detail["shortfalls"]:
            print(
                f"SHORT: {short['sku']} allocated {short['qty_allocated']} "
                f"of {short['qty_ordered']} (short {short['qty_short']})"
            )
    print_table(
        ["SKU", "Product", "Ordered", "Reserved", "Picked", "Shipped", "Short"],
        [
            [
                line["sku"],
                line["product_name"],
                line["qty_ordered"],
                line["qty_reserved"],
                line["qty_picked"],
                line["qty_shipped"],
                line["qty_short"],
            ]
            for line in detail["lines"]
        ],
    )
    allocations = [
        allocation
        for line in detail["lines"]
        for allocation in line["allocations"]
        if allocation["status"] != "released"
    ]
    if allocations:
        print_table(
            ["Alloc", "SKU", "Lot", "Expiry", "Location", "Qty", "Status"],
            [
                [
                    allocation["id"],
                    allocation["sku"],
                    allocation["lot_code"],
                    allocation["expiry_date"] or "-",
                    allocation["location_code"],
                    allocation["qty_units"],
                    allocation["status"],
                ]
                for allocation in allocations
            ],
        )


def _parse_line_spec(spec: str) -> tuple[str, int]:
    sku, separator, qty = spec.rpartition(":")
    if not separator or not sku.strip():
        raise ValidationError(f"line must look like SKU:QTY, got {spec!r}")
    try:
        amount = int(qty)
    except ValueError:
        raise ValidationError(f"line quantity must be a whole number, got {spec!r}") from None
    return sku.strip(), amount


def _create(args: argparse.Namespace) -> int:
    detail = orders.create_order(
        args.conn,
        customer_code=args.customer,
        reference=args.reference,
        requested_ship_at=args.ship_at,
        carrier=args.carrier,
        priority=args.priority,
        note=args.note,
        lines=[_parse_line_spec(spec) for spec in args.line or []],
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _add_line(args: argparse.Namespace) -> int:
    detail = orders.add_line(
        args.conn,
        reference=args.reference,
        sku=args.sku,
        qty=args.qty,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _update(args: argparse.Namespace) -> int:
    detail = orders.update_order(
        args.conn,
        reference=args.reference,
        requested_ship_at=args.ship_at,
        carrier=args.carrier,
        priority=args.priority,
        note=args.note,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _list(args: argparse.Namespace) -> int:
    rows = orders_reports.list_orders(
        args.conn,
        customer_code=args.customer,
        status=args.status,
        ship_from=args.ship_from,
        ship_to=args.ship_to,
        limit=args.limit,
        offset=args.offset,
    )
    if args.json:
        emit(rows, as_json=True)
    else:
        print_table(
            ["Reference", "Customer", "Status", "Ship by", "Pri", "Ordered", "Picked", "Shipped"],
            [
                [
                    row["reference"],
                    row["customer_code"],
                    row["status"],
                    row["requested_ship_at"] or "-",
                    row["priority"],
                    row["qty_ordered"],
                    row["qty_picked"],
                    row["qty_shipped"],
                ]
                for row in rows
            ],
        )
    return 0


def _show(args: argparse.Namespace) -> int:
    _print_order(orders.get_order(args.conn, args.reference), as_json=args.json)
    return 0


def _confirm(args: argparse.Namespace) -> int:
    as_of: date | None = parse_date(args.as_of, field="as of") if args.as_of else None
    confirm = orders.confirm_partial if args.partial else orders.confirm_order
    detail = confirm(
        args.conn,
        args.reference,
        override_credit=args.override_credit,
        as_of=as_of,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _start_picking(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.start_picking(args.conn, args.reference, actor=args.actor)
    _print_order(detail, as_json=args.json)
    return 0


from frostline.orders_cli_fulfilment import _cancel as _cancel  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _deliver as _deliver  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _pack as _pack  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _pick as _pick  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _pick_list as _pick_list  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _ship as _ship  # noqa: E402, PLC0414
from frostline.orders_cli_fulfilment import _short_pick as _short_pick  # noqa: E402, PLC0414
from frostline.orders_cli_register import _fill_rate as _fill_rate  # noqa: E402, PLC0414
from frostline.orders_cli_register import _overdue as _overdue  # noqa: E402, PLC0414
from frostline.orders_cli_register import (  # noqa: E402
    _register_draft,
    _register_fulfilment,
    _register_reports,
)


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    commands = group(subparsers, "order", "outbound orders and fulfilment")
    _register_draft(commands)
    _register_fulfilment(commands)
    _register_reports(commands)
