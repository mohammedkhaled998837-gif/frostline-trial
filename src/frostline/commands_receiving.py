"""CLI for inbound receiving: ``frostline receipt ...``."""

from __future__ import annotations

import argparse
from typing import Any

from frostline import receiving, receiving_reports
from frostline.command_common import emit_result, group
from frostline.errors import ValidationError
from frostline.render import emit, print_dict_table, print_table


def _parse_line_spec(spec: str) -> receiving.ReceiptLineInput:
    """Parse ``SKU:LOT_CODE:EXPECTED_QTY[:EXPIRY_DATE]`` from the CLI."""
    parts = spec.split(":")
    if len(parts) not in (3, 4):
        raise ValidationError(
            f"--line must look like SKU:LOT_CODE:EXPECTED_QTY[:EXPIRY_DATE], got {spec!r}"
        )
    try:
        expected_qty = int(parts[2])
    except ValueError:
        raise ValidationError(
            f"--line expected quantity must be a whole number in {spec!r}"
        ) from None
    return receiving.ReceiptLineInput(
        sku=parts[0],
        lot_code=parts[1],
        expected_qty=expected_qty,
        expiry_date=parts[3] if len(parts) == 4 else "",
    )


def _create(args: argparse.Namespace) -> int:
    summary = receiving.create_receipt(
        args.conn,
        reference=args.reference,
        customer_code=args.customer,
        expected_at=args.expected_at,
        dock_door=args.dock_door or "",
        carrier=args.carrier or "",
        note=args.note or "",
        lines=tuple(_parse_line_spec(spec) for spec in args.line or []),
        allow_expired=args.allow_expired,
        actor=args.actor,
    )
    return _emit_receipt(args, summary)


def _add_line(args: argparse.Namespace) -> int:
    line = receiving.add_line(
        args.conn,
        reference=args.reference,
        line=receiving.ReceiptLineInput(
            sku=args.sku,
            lot_code=args.lot,
            expected_qty=args.qty,
            expiry_date=args.expiry or "",
        ),
        allow_expired=args.allow_expired,
        actor=args.actor,
    )
    return emit_result(args, line)


def _list(args: argparse.Namespace) -> int:
    rows = receiving_reports.list_receipts(
        args.conn,
        customer_code=args.customer,
        status=args.status,
        expected_from=args.expected_from,
        expected_to=args.expected_to,
        limit=args.limit,
        offset=args.offset,
    )
    return _emit_receipt_list(args, rows)


def _show(args: argparse.Namespace) -> int:
    return _emit_receipt(args, receiving.get_receipt(args.conn, reference=args.reference))


def _arrive(args: argparse.Namespace) -> int:
    summary = receiving.arrive_receipt(
        args.conn,
        reference=args.reference,
        at=args.at,
        dock_door=args.dock_door,
        actor=args.actor,
    )
    return _emit_receipt(args, summary)


def _start(args: argparse.Namespace) -> int:
    summary = receiving.start_receiving(args.conn, reference=args.reference, actor=args.actor)
    return _emit_receipt(args, summary)


def _receive(args: argparse.Namespace) -> int:
    result = receiving.receive_line(
        args.conn,
        reference=args.reference,
        line_id=args.line,
        qty=args.qty,
        damaged_qty=args.damaged,
        location_code=args.location,
        damaged_location_code=args.damaged_location,
        damage_reason=args.damage_reason or "",
        allow_over=args.allow_over,
        allow_expired=args.allow_expired,
        actor=args.actor,
    )
    if args.json:
        emit(result, as_json=True)
        return 0
    line = result["line"]
    print(
        f"Receipt {result['reference']} line {line['id']} ({line['sku']} "
        f"lot {line['lot_code']}): received {line['received_qty']}/"
        f"{line['expected_qty']}, damaged {line['damaged_qty']}, "
        f"status {line['line_status']}; receipt progress "
        f"{result['progress_percent']}%"
    )
    if result["location_code"]:
        print(f"Put away in {result['location_code']}")
    if result["damaged_lot_code"]:
        print(
            f"Damaged units quarantined as lot {result['damaged_lot_code']} "
            f"in {result['damaged_location_code']}"
        )
    return 0


def _complete(args: argparse.Namespace) -> int:
    summary = receiving.complete_receipt(
        args.conn,
        reference=args.reference,
        short_close=args.short_close,
        note=args.note or "",
        actor=args.actor,
    )
    return _emit_receipt(args, summary)


def _cancel(args: argparse.Namespace) -> int:
    summary = receiving.cancel_receipt(
        args.conn, reference=args.reference, reason=args.reason or "", actor=args.actor
    )
    return _emit_receipt(args, summary)


def _schedule(args: argparse.Namespace) -> int:
    rows = receiving_reports.dock_schedule(args.conn, day=args.date)
    return _emit_receipt_list(args, rows)


def _discrepancies(args: argparse.Namespace) -> int:
    report = receiving_reports.discrepancies(args.conn, start=args.start, end=args.end)
    if args.json:
        emit(report, as_json=True)
        return 0
    columns = [
        "reference",
        "customer_code",
        "sku",
        "lot_code",
        "expected_qty",
        "received_qty",
        "damaged_qty",
        "short_qty",
        "over_qty",
        "completed_at",
    ]
    print_dict_table(columns, report["lines"])
    totals = report["totals"]
    print(
        f"\n{totals['line_count']} discrepant lines on {totals['receipt_count']} "
        f"receipts: short {totals['short_qty']}, over {totals['over_qty']}, "
        f"damaged {totals['damaged_qty']}"
    )
    return 0


def _suggest_putaway(args: argparse.Namespace) -> int:
    suggestions = receiving_reports.suggest_putaway(
        args.conn,
        reference=args.reference,
        line_id=args.line,
        qty=args.qty,
        limit=args.limit,
    )
    if args.json:
        emit(suggestions, as_json=True)
        return 0
    columns = [
        "location_code",
        "chamber_code",
        "chamber_kind",
        "kind",
        "capacity_units",
        "used_units",
        "free_units",
        "same_lot_units",
        "same_product_units",
    ]
    rows = []
    for entry in suggestions:
        row = []
        for column in columns:
            value = entry.get(column, "")
            row.append("unlimited" if column == "free_units" and value is None else value)
        rows.append(row)
    print_table(columns, rows)
    return 0


def register(subparsers: Any) -> None:
    group_subparsers = group(
        subparsers, "receipt", "inbound receipts: booking, arrival, receiving, putaway"
    )
    _register_lifecycle(group_subparsers)
    _register_queries(group_subparsers)


from frostline.receiving_cli_presentation import (  # noqa: E402
    _LINE_COLUMNS,  # noqa: F401
    _RECEIPT_COLUMNS,  # noqa: F401
    _emit_receipt,
    _emit_receipt_list,
)
from frostline.receiving_cli_register import (  # noqa: E402
    _register_lifecycle,
    _register_queries,
)
