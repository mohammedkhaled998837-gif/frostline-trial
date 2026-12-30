"""Fulfilment handlers for the order CLI group.

Split from :mod:`frostline.commands_orders` (which owns the draft and
confirmation handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import orders_fulfilment
from frostline.render import emit, print_table


def _pick_list(args: argparse.Namespace) -> int:
    rows = orders_fulfilment.pick_list(args.conn, args.reference)
    if args.json:
        emit(rows, as_json=True)
    else:
        print_table(
            ["Alloc", "Chamber", "Location", "SKU", "Lot", "Expiry", "Qty"],
            [
                [
                    row["allocation_id"],
                    row["chamber_code"],
                    row["location_code"],
                    row["sku"],
                    row["lot_code"],
                    row["expiry_date"] or "-",
                    row["qty_units"],
                ]
                for row in rows
            ],
        )
    return 0


def _pick(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.pick_allocation(
        args.conn,
        args.reference,
        allocation_id=args.allocation_id,
        qty=args.qty,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _short_pick(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.report_short_pick(
        args.conn,
        args.reference,
        allocation_id=args.allocation_id,
        picked_qty=args.picked_qty,
        reason=args.reason,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _pack(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.pack_order(
        args.conn,
        args.reference,
        allow_short=args.allow_short,
        note=args.note,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _ship(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.ship_order(
        args.conn,
        args.reference,
        carrier=args.carrier,
        tracking=args.tracking,
        shipped_at=args.shipped_at,
        actor=args.actor,
    )
    _print_order(detail, as_json=args.json)
    return 0


def _deliver(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.deliver_order(args.conn, args.reference, actor=args.actor)
    _print_order(detail, as_json=args.json)
    return 0


def _cancel(args: argparse.Namespace) -> int:
    detail = orders_fulfilment.cancel_order(
        args.conn, args.reference, reason=args.reason, actor=args.actor
    )
    _print_order(detail, as_json=args.json)
    return 0


# Imported last: commands_orders re-exports the handlers above from its
# own bottom import, so importing _print_order at the top would deadlock
# when this module is loaded first. The handlers only need it at call time.
from frostline.commands_orders import _print_order  # noqa: E402
