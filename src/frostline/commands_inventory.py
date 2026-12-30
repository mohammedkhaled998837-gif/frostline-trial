"""CLI groups for inventory: ``lot``, ``stock``, and ``movement``."""

from __future__ import annotations

import argparse
from typing import Any

from frostline import inventory
from frostline.command_common import emit_result, result_handler
from frostline.errors import ValidationError
from frostline.render import emit, print_dict_table
from frostline.timeutil import parse_date


def _today_arg(args: argparse.Namespace) -> Any:
    return parse_date(args.today, field="today") if args.today else None


# --- lot commands -----------------------------------------------------------


def _lot_add(args: argparse.Namespace) -> int:
    create = inventory.get_or_create_lot if args.get_or_create else inventory.create_lot
    result = create(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        lot_code=args.lot_code,
        expiry_date=args.expiry or "",
        received_at=args.received_at or "",
        status=args.status,
        actor=args.actor,
    )
    return emit_result(args, result)


def _lot_list(args: argparse.Namespace) -> int:
    result = inventory.list_lots(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        status=args.status,
        expiring_within_days=args.expiring_within,
        expired_only=args.expired,
        today=_today_arg(args),
        limit=args.limit,
        offset=args.offset,
    )
    return emit_result(args, result)


def _lot_show(args: argparse.Namespace) -> int:
    if args.lot_id is not None:
        result = inventory.lot_detail(args.conn, lot_id=args.lot_id)
    elif args.customer and args.sku and args.lot_code:
        found = inventory.find_lot(
            args.conn, customer_code=args.customer, sku=args.sku, lot_code=args.lot_code
        )
        result = inventory.lot_detail(args.conn, lot_id=int(found["id"]))
    else:
        raise ValidationError("give a lot id, or --customer, --sku, and --lot-code together")
    return emit_result(args, result)


_lot_status = result_handler(
    inventory.set_lot_status,
    (("lot_id", "lot_id"), ("status", "status"), ("reason", "reason")),
    empty_defaults=("reason",),
)


def _lot_expiring(args: argparse.Namespace) -> int:
    result = inventory.expiry_report(
        args.conn,
        within_days=args.within_days,
        today=_today_arg(args),
        customer_code=args.customer,
    )
    if args.json:
        emit(result, as_json=True)
    else:
        print(f"Expiring within {result['within_days']} days of {result['today']}:")
        emit(result["expiring"], as_json=False)
        print(f"Already expired ({result['expired_units']} units):")
        emit(result["expired"], as_json=False)
    return 0


# --- stock commands ---------------------------------------------------------


def _stock_plan_fefo(args: argparse.Namespace) -> int:
    result = inventory.plan_fefo(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        qty=args.qty,
        today=_today_arg(args),
        allow_partial=args.allow_partial,
    )
    if args.json:
        emit(result, as_json=True)
    else:
        print(
            f"FEFO plan for {result['customer_code']}:{result['sku']}: "
            f"{result['allocated_units']} of {result['requested_units']} units"
            + (f" (short {result['shortfall_units']})" if result["shortfall_units"] else "")
        )
        print_dict_table(
            ["lot_id", "lot_code", "expiry_date", "location_code", "qty_units"],
            result["lines"],
        )
    return 0


# --- movement commands ------------------------------------------------------


def _movement_list(args: argparse.Namespace) -> int:
    result = inventory.list_movements(
        args.conn,
        lot_id=args.lot_id,
        customer_code=args.customer,
        sku=args.sku,
        location_code=args.location,
        kind=args.kind,
        date_from=args.date_from,
        date_to=args.date_to,
        limit=args.limit,
        offset=args.offset,
    )
    return emit_result(args, result)


def _movement_verify(args: argparse.Namespace) -> int:
    if args.lot_id is not None:
        result: Any = inventory.verify_lot(args.conn, lot_id=args.lot_id)
    else:
        result = inventory.verify_inventory(args.conn)
    emit(result, as_json=args.json)
    return 0 if result["ok"] else 1


# Stock handlers live in ``inventory_stock_cli`` (split for size);
# re-exported here so registration keeps one import. This import
# must precede the registration import below, which reads the
# handlers back from this module.
from frostline.inventory_stock_cli import _LOT_LOCATION_QTY as _LOT_LOCATION_QTY  # noqa: E402, I001, PLC0414
from frostline.inventory_stock_cli import _stock_add as _stock_add  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_adjust as _stock_adjust  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_list as _stock_list  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_move as _stock_move  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_release as _stock_release  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_remove as _stock_remove  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_reserve as _stock_reserve  # noqa: E402, PLC0414
from frostline.inventory_stock_cli import _stock_show as _stock_show  # noqa: E402, PLC0414

# --- registration -----------------------------------------------------------

from frostline.inventory_cli_register import (  # noqa: E402
    _register_lot,
    _register_movement,
    _register_stock,
)
from frostline.inventory_cli_register import (  # noqa: E402
    _register_stock_changes as _register_stock_changes,  # noqa: PLC0414
)


def register(subparsers: Any) -> None:
    _register_lot(subparsers)
    _register_stock(subparsers)
    _register_movement(subparsers)
