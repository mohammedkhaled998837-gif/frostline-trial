"""CLI leaf handlers for inventory stock positions and changes.

Split from :mod:`frostline.commands_inventory`, which re-exports
these handlers so registration keeps one import. Listing and the
availability views read stock; the change leaves (add, move,
adjust, remove, reserve, release) share one argument mapping.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import inventory
from frostline.command_common import result_handler
from frostline.command_scaffold import emit_result
from frostline.errors import ValidationError


def _stock_list(args: argparse.Namespace) -> int:
    result = inventory.list_stock(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        lot_id=args.lot_id,
        location_code=args.location,
        chamber_code=args.chamber,
        include_empty=args.include_empty,
        limit=args.limit,
        offset=args.offset,
    )
    return emit_result(args, result)


def _stock_show(args: argparse.Namespace) -> int:
    modes = sum(
        [
            bool(args.customer and args.sku),
            bool(args.location),
            args.lot_id is not None,
            bool(args.customer and not args.sku),
        ]
    )
    if modes != 1:
        raise ValidationError(
            "choose one view: --customer with --sku, --customer alone, --location, or --lot-id"
        )
    if args.customer and args.sku:
        result: Any = inventory.product_availability(
            args.conn, customer_code=args.customer, sku=args.sku
        )
    elif args.customer:
        result = inventory.customer_availability(args.conn, customer_code=args.customer)
    elif args.location:
        result = inventory.location_stock(args.conn, location_code=args.location)
    else:
        result = inventory.lot_detail(args.conn, lot_id=int(args.lot_id))
    return emit_result(args, result)


_LOT_LOCATION_QTY = (("lot_id", "lot_id"), ("location_code", "location"), ("qty", "qty"))
_stock_add = result_handler(
    inventory.add_stock,
    (
        *_LOT_LOCATION_QTY,
        ("kind", "kind"),
        ("reference", "reference"),
        ("note", "note"),
        ("charge_receiving", "charge_receiving"),
    ),
    empty_defaults=("reference", "note"),
)
_stock_move = result_handler(
    inventory.move_stock,
    (
        ("lot_id", "lot_id"),
        ("from_location_code", "from_location"),
        ("to_location_code", "to_location"),
        ("qty", "qty"),
        ("reference", "reference"),
        ("note", "note"),
    ),
    empty_defaults=("reference", "note"),
)
_stock_adjust = result_handler(
    inventory.adjust_stock,
    (
        ("lot_id", "lot_id"),
        ("location_code", "location"),
        ("new_qty", "qty"),
        ("delta", "delta"),
        ("reason", "reason"),
        ("kind", "kind"),
    ),
)
_stock_remove = result_handler(
    inventory.remove_stock,
    (
        *_LOT_LOCATION_QTY,
        ("kind", "kind"),
        ("reference", "reference"),
        ("note", "note"),
        ("allow_reserved", "allow_reserved"),
    ),
    empty_defaults=("reference", "note"),
)
_stock_reserve = result_handler(
    inventory.reserve_units,
    (*_LOT_LOCATION_QTY, ("reference", "reference")),
    empty_defaults=("reference",),
)
_stock_release = result_handler(
    inventory.release_units,
    (*_LOT_LOCATION_QTY, ("reference", "reference")),
    empty_defaults=("reference",),
)
