"""CLI leaf handlers for inter-site transfers.

Split from :mod:`frostline.commands_sites` (which owns the site
handlers and re-exports these) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import sites, sites_transfers
from frostline.errors import ValidationError
from frostline.render import emit, print_table


def _parse_create_line(spec: str) -> dict[str, Any]:
    parts = spec.split(":")
    if len(parts) != 6:
        raise ValidationError(
            f"transfer line must be CUSTOMER:SKU:LOT:FROM_LOCATION:TO_LOCATION:QTY, got {spec!r}"
        )
    customer, sku, lot, source, destination, qty = parts
    if not qty.isdigit():
        raise ValidationError(f"transfer line quantity must be a whole number, got {qty!r}")
    return {
        "customer_code": customer,
        "sku": sku,
        "lot_code": lot,
        "from_location_code": source,
        "to_location_code": destination,
        "qty": int(qty),
    }


def _parse_arrival_line(spec: str) -> dict[str, Any]:
    parts = spec.split(":")
    if len(parts) not in (3, 4):
        raise ValidationError(
            f"arrival line must be LINE_ID:RECEIVED:DAMAGED[:QUARANTINE_LOCATION], got {spec!r}"
        )
    line_id, received, damaged = parts[:3]
    if not (line_id.isdigit() and received.isdigit() and damaged.isdigit()):
        raise ValidationError(f"arrival line numbers must be whole numbers, got {spec!r}")
    arrival: dict[str, Any] = {
        "line_id": int(line_id),
        "qty_received": int(received),
        "qty_damaged": int(damaged),
    }
    if len(parts) == 4:
        arrival["quarantine_location_code"] = parts[3]
    return arrival


def _transfer_view(args: argparse.Namespace, transfer: dict[str, Any]) -> int:
    if args.json:
        emit(transfer, as_json=True)
        return 0
    print(  # noqa: T201
        f"{transfer['reference']}: {transfer['from_site_code']} -> "
        f"{transfer['to_site_code']} [{transfer['status']}] "
        f"planned {transfer['total_planned_units']}, "
        f"in transit {transfer['total_in_transit_units']}, "
        f"received {transfer['total_received_units']}, "
        f"damaged {transfer['total_damaged_units']}, "
        f"short {transfer['total_short_units']}"
    )
    print_table(
        ["line", "product", "lot", "from", "to", "planned", "received", "damaged", "short"],
        [
            [
                line["id"],
                f"{line['customer_code']}:{line['sku']}",
                line["lot_code"],
                line["from_location_code"],
                line["to_location_code"],
                line["qty_planned"],
                line["qty_received"],
                line["qty_damaged"],
                line["qty_short"],
            ]
            for line in transfer["lines"]
        ],
    )
    return 0


def _cmd_transfer_create(args: argparse.Namespace) -> int:
    transfer = sites_transfers.create_transfer(
        args.conn,
        from_site_code=args.from_site,
        to_site_code=args.to_site,
        lines=[_parse_create_line(spec) for spec in args.line],
        reference=args.reference or "",
        carrier=args.carrier or "",
        note=args.note or "",
        actor=args.actor,
    )
    return _transfer_view(args, transfer)


def _cmd_transfer_list(args: argparse.Namespace) -> int:
    rows = sites.list_transfers(
        args.conn,
        status=args.status,
        from_site_code=args.from_site,
        to_site_code=args.to_site,
        limit=args.limit,
        offset=args.offset,
    )
    if args.json:
        emit(rows, as_json=True)
        return 0
    print_table(
        ["reference", "from", "to", "status", "planned", "in transit", "received"],
        [
            [
                r["reference"],
                r["from_site_code"],
                r["to_site_code"],
                r["status"],
                r["total_planned_units"],
                r["total_in_transit_units"],
                r["total_received_units"],
            ]
            for r in rows
        ],
    )
    return 0


def _cmd_transfer_show(args: argparse.Namespace) -> int:
    return _transfer_view(args, sites.get_transfer(args.conn, args.reference))


def _cmd_transfer_dispatch(args: argparse.Namespace) -> int:
    transfer = sites_transfers.dispatch_transfer(args.conn, args.reference, actor=args.actor)
    return _transfer_view(args, transfer)


def _cmd_transfer_cancel(args: argparse.Namespace) -> int:
    transfer = sites_transfers.cancel_transfer(args.conn, args.reference, actor=args.actor)
    return _transfer_view(args, transfer)


def _cmd_transfer_arrive(args: argparse.Namespace) -> int:
    transfer = sites_transfers.arrive_transfer(
        args.conn,
        args.reference,
        [_parse_arrival_line(spec) for spec in args.line or []],
        close=args.close,
        damage_reason=args.damage_reason or "",
        actor=args.actor,
    )
    return _transfer_view(args, transfer)


def _cmd_transfer_in_transit(args: argparse.Namespace) -> int:
    rows = sites.in_transit_report(args.conn, args.site)
    if args.json:
        emit(rows, as_json=True)
        return 0
    print_table(
        ["reference", "from", "to", "product", "lot", "units", "dispatched"],
        [
            [
                r["reference"],
                r["from_site_code"],
                r["to_site_code"],
                f"{r['customer_code']}:{r['sku']}",
                r["lot_code"],
                r["in_transit_units"],
                r["dispatched_at"],
            ]
            for r in rows
        ],
    )
    return 0
