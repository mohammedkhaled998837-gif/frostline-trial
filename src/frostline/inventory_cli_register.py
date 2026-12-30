"""CLI registration for the inventory group leaves.

Split from :mod:`frostline.commands_inventory` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.argsutil import add_pagination
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.commands_inventory import (
    _lot_add,
    _lot_expiring,
    _lot_list,
    _lot_show,
    _lot_status,
    _movement_list,
    _movement_verify,
    _stock_add,
    _stock_adjust,
    _stock_list,
    _stock_move,
    _stock_plan_fefo,
    _stock_release,
    _stock_remove,
    _stock_reserve,
    _stock_show,
)
from frostline.inventory_common import MOVEMENT_KINDS


def _register_lot(subparsers: Any) -> None:
    lot_sub = group(subparsers, "lot", "expiry-dated product lots")

    parser = _leaf(lot_sub, "add", "register a lot for a product", _lot_add)
    parser.add_argument("--customer", required=True, help="customer code")
    parser.add_argument("--sku", required=True, help="product SKU")
    parser.add_argument("--lot-code", required=True, help="lot code, unique per product")
    parser.add_argument("--expiry", help="expiry date, YYYY-MM-DD")
    parser.add_argument("--received-at", help="received timestamp or date")
    parser.add_argument("--status", default="available", choices=("available", "quarantine"))
    parser.add_argument(
        "--get-or-create",
        action="store_true",
        help="return the existing lot instead of failing on a duplicate code",
    )

    parser = _leaf(lot_sub, "list", "list lots, earliest expiry first", _lot_list)
    parser.add_argument("--customer", help="only this customer's lots")
    parser.add_argument("--sku", help="only this SKU")
    parser.add_argument(
        "--status",
        choices=("available", "quarantine", "damaged", "expired", "depleted"),
    )
    parser.add_argument("--expiring-within", type=int, metavar="DAYS")
    parser.add_argument("--expired", action="store_true", help="only expired lots")
    parser.add_argument("--today", help="reference date, YYYY-MM-DD (default: today)")
    add_pagination(parser)

    parser = _leaf(lot_sub, "show", "show a lot and its stock by location", _lot_show)
    parser.add_argument("lot_id", nargs="?", type=int, help="lot id")
    parser.add_argument("--customer", help="customer code (with --sku/--lot-code)")
    parser.add_argument("--sku", help="product SKU")
    parser.add_argument("--lot-code", help="lot code")

    parser = _leaf(lot_sub, "status", "change a lot's status", _lot_status)
    parser.add_argument("lot_id", type=int)
    parser.add_argument(
        "status",
        choices=("available", "quarantine", "damaged", "expired", "depleted"),
    )
    parser.add_argument("--reason", help="why the status is changing")

    parser = _leaf(lot_sub, "expiring", "lots expiring soon or already expired", _lot_expiring)
    parser.add_argument("--within-days", type=int, default=30)
    parser.add_argument("--today", help="reference date, YYYY-MM-DD (default: today)")
    parser.add_argument("--customer", help="only this customer's lots")


def _register_stock(subparsers: Any) -> None:
    stock_sub = group(subparsers, "stock", "stock positions and movements")

    parser = _leaf(stock_sub, "list", "list stock positions", _stock_list)
    parser.add_argument("--customer")
    parser.add_argument("--sku")
    parser.add_argument("--lot-id", type=int)
    parser.add_argument("--location", help="location code")
    parser.add_argument("--chamber", help="chamber code")
    parser.add_argument("--include-empty", action="store_true")
    add_pagination(parser, default_limit=200)

    parser = _leaf(stock_sub, "show", "availability or position detail", _stock_show)
    parser.add_argument("--customer")
    parser.add_argument("--sku")
    parser.add_argument("--location", help="location code")
    parser.add_argument("--lot-id", type=int)

    _register_stock_changes(stock_sub)

    parser = _leaf(stock_sub, "plan-fefo", "plan a first-expired-first-out draw", _stock_plan_fefo)
    parser.add_argument("--customer", required=True)
    parser.add_argument("--sku", required=True)
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument("--today", help="reference date, YYYY-MM-DD (default: today)")
    parser.add_argument("--allow-partial", action="store_true")


def _register_stock_changes(stock_sub: Any) -> None:
    parser = _leaf(stock_sub, "add", "add units at a location", _stock_add)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--location", required=True, help="location code")
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument(
        "--kind",
        required=True,
        choices=("receive", "opening", "putaway", "return"),
        help="receive needs --reference as its authorization number; opening is opening balance",
    )
    parser.add_argument(
        "--reference",
        help="authorization number for --kind receive; opening reference otherwise",
    )
    parser.add_argument(
        "--charge-receiving",
        action="store_true",
        help="opening only: charge receiving fees for this opening balance",
    )
    parser.add_argument("--note")

    parser = _leaf(stock_sub, "move", "move units between locations", _stock_move)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--from", dest="from_location", required=True)
    parser.add_argument("--to", dest="to_location", required=True)
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument("--reference")
    parser.add_argument("--note")

    parser = _leaf(stock_sub, "adjust", "correct a counted quantity", _stock_adjust)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--location", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--qty", type=int, help="the counted quantity now present")
    group.add_argument("--delta", type=int, help="signed correction to apply")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--kind", default="adjust", choices=("adjust", "count"))

    parser = _leaf(stock_sub, "remove", "remove units from a location", _stock_remove)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--location", required=True)
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument(
        "--kind",
        default="dispose",
        choices=("pick", "ship", "damage", "dispose"),
    )
    parser.add_argument(
        "--allow-reserved",
        action="store_true",
        help="units may leave with their reservation (allocated picking)",
    )
    parser.add_argument("--reference")
    parser.add_argument("--note")

    parser = _leaf(stock_sub, "reserve", "reserve available units", _stock_reserve)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--location", required=True)
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument("--reference")

    parser = _leaf(stock_sub, "release", "release reserved units", _stock_release)
    parser.add_argument("--lot-id", type=int, required=True)
    parser.add_argument("--location", required=True)
    parser.add_argument("--qty", type=int, required=True)
    parser.add_argument("--reference")


def _register_movement(subparsers: Any) -> None:
    movement_sub = group(subparsers, "movement", "the stock movement ledger")

    parser = _leaf(movement_sub, "list", "list ledger entries, newest first", _movement_list)
    parser.add_argument("--lot-id", type=int)
    parser.add_argument("--customer")
    parser.add_argument("--sku")
    parser.add_argument("--location", help="either leg of the movement")
    parser.add_argument("--kind", choices=MOVEMENT_KINDS)
    parser.add_argument("--from", dest="date_from", help="date or timestamp")
    parser.add_argument("--to", dest="date_to", help="date or timestamp")
    add_pagination(parser, default_limit=200)

    parser = _leaf(
        movement_sub,
        "verify",
        "recompute stock from the ledger and report drift",
        _movement_verify,
    )
    parser.add_argument("--lot-id", type=int, help="verify one lot (default: all)")
