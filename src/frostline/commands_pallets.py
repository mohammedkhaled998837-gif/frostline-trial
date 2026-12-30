"""CLI group: pallets (exchange types, movements, balances, aging).

Examples:
    frostline pallets type add EUR "EUR exchange pallet" --deposit 12.50
    frostline pallets type add ONE-WAY "Disposable pallet" --non-exchangeable
    frostline pallets move EUR received_in 200 --reference-kind manual \\
        --reference-code POOL-DELIVERY-9
    frostline pallets move EUR shipped_out 40 --customer ACME \\
        --reference-kind order --reference-code ORD-1001
    frostline pallets move EUR returned 35 --customer ACME
    frostline pallets move EUR damaged 3 --reason "forklift tine damage"
    frostline pallets balance ACME
    frostline pallets liability
    frostline pallets aging --as-of 2026-12-26
    frostline pallets verify
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import pallets
from frostline.command_common import (
    emit_result,
    emit_rows,
    group,
    leaf,
)
from frostline.money import parse_cents


def _type_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        pallets.create_pallet_type(
            args.conn,
            code=args.code,
            name=args.name,
            deposit_cents=parse_cents(args.deposit, field="deposit") if args.deposit else 0,
            exchangeable=not args.non_exchangeable,
            note=args.note,
            actor=args.actor,
        ),
    )


def _type_list(args: argparse.Namespace) -> int:
    rows = pallets.list_pallet_types(args.conn, status=args.status, limit=args.limit)
    return emit_rows(
        args,
        rows,
        [
            "code",
            "name",
            "exchangeable",
            "deposit",
            "status",
            "stock_on_hand",
            "repair_pool",
        ],
    )


def _type_show(args: argparse.Namespace) -> int:
    return emit_result(args, pallets.get_pallet_type(args.conn, args.code))


def _type_update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        pallets.update_pallet_type(
            args.conn,
            args.code,
            name=args.name,
            deposit_cents=(
                parse_cents(args.deposit, field="deposit") if args.deposit is not None else None
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _type_retire(args: argparse.Namespace) -> int:
    return emit_result(args, pallets.retire_pallet_type(args.conn, args.code, actor=args.actor))


def _move(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        pallets.record_movement(
            args.conn,
            args.type_code,
            kind=args.kind,
            qty=args.qty,
            customer_code=args.customer,
            reference_kind=args.reference_kind or "",
            reference_code=args.reference_code or "",
            reason=args.reason,
            note=args.note,
            occurred_at=args.at,
            actor=args.actor,
        ),
    )


def _movements(args: argparse.Namespace) -> int:
    rows = pallets.list_movements(
        args.conn,
        type_code=args.type_code,
        customer_code=args.customer,
        kind=args.kind,
        limit=args.limit,
    )
    return emit_rows(
        args,
        rows,
        [
            "id",
            "occurred_at",
            "pallet_type_code",
            "kind",
            "qty",
            "customer_code",
            "reference_kind",
            "reference_code",
            "reason",
        ],
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "pallets", "exchangeable pallets, balances, deposit liability")
    _register_types(leaves)
    move = leaf(leaves, "move", "record a pallet movement", _move)
    move.add_argument("type_code")
    move.add_argument("kind", choices=pallets.MOVEMENT_KINDS)
    move.add_argument("qty", type=int)
    move.add_argument("--customer")
    move.add_argument("--reference-kind", choices=pallets.REFERENCE_KINDS)
    move.add_argument("--reference-code")
    move.add_argument("--reason", default="", help="required for damaged/lost write-offs")
    move.add_argument("--note", default="")
    move.add_argument("--at", help="movement timestamp, e.g. 2026-12-01T08:00:00Z")
    movements = leaf(leaves, "movements", "list ledger movements, newest first", _movements)
    movements.add_argument("--type", dest="type_code")
    movements.add_argument("--customer")
    movements.add_argument("--kind", choices=pallets.MOVEMENT_KINDS)
    movements.add_argument("--limit", type=int, default=100)
    stock = leaf(leaves, "stock", "warehouse stock per pallet type", _stock)
    stock.add_argument("type_code", nargs="?")
    balance = leaf(leaves, "balance", "customer exchange balances", _balance)
    balance.add_argument("customer", nargs="?")
    balance.add_argument("--type", dest="type_code")
    leaf(leaves, "liability", "deposit liability report", _liability)
    aging = leaf(leaves, "aging", "age of pallets still out with customers", _aging)
    aging.add_argument("--customer")
    aging.add_argument("--as-of", help="aging date YYYY-MM-DD (default today)")
    leaf(leaves, "verify", "replay the ledger and report invariant breaks", _verify)


def _register_types(leaves: Any) -> None:
    sub = group(leaves, "type", "pallet type registry")
    add = leaf(sub, "add", "register a pallet type", _type_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--deposit", help="deposit per pallet, e.g. 12.50")
    add.add_argument(
        "--non-exchangeable",
        action="store_true",
        help="one-way pallets: stock only, no customer balance",
    )
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list pallet types with stock", _type_list)
    listing.add_argument("--status", choices=pallets.TYPE_STATUSES)
    listing.add_argument("--limit", type=int, default=500)
    show = leaf(sub, "show", "show a pallet type", _type_show)
    show.add_argument("code")
    update = leaf(sub, "update", "rename a type or change its deposit", _type_update)
    update.add_argument("code")
    update.add_argument("--name")
    update.add_argument("--deposit", help="new deposit per pallet, e.g. 15.00")
    update.add_argument("--note")
    retire = leaf(sub, "retire", "retire a pallet type", _type_retire)
    retire.add_argument("code")


from frostline.pallets_cli_reports import (  # noqa: E402
    BALANCE_COLUMNS,  # noqa: F401
    _aging,
    _balance,
    _liability,
    _stock,
    _verify,
)
