"""CLI group: returns (customer RMAs).

Examples:
    frostline returns authorize ACME --reason "damaged in transit" \\
        --order ORD-1001 --line SKU-1:10:12.50 --restock-fee-percent 10
    frostline returns receive RMA-2026-0001 SKU-1 10 --location Q-01
    frostline returns inspect RMA-2026-0001 SKU-1 restock 8 \\
        --expiry 2027-06-01 --to A-01-1
    frostline returns inspect RMA-2026-0001 SKU-1 dispose 2 \\
        --reason "crushed cases"
    frostline returns close RMA-2026-0001 --credit-note CN-2026-0001
    frostline returns report --from 2026-12-01 --to 2026-12-26
"""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import Any

from frostline import returns, returns_inspection, returns_reports
from frostline.command_common import emit_document, emit_report_rows, emit_rows, group, leaf
from frostline.errors import ValidationError
from frostline.money import parse_cents
from frostline.sla import parse_percent_bp
from frostline.timeutil import format_date, today_utc

_LINE_COLUMNS = [
    "sku",
    "expected_qty",
    "received_qty",
    "restocked_qty",
    "quarantined_qty",
    "disposed_qty",
    "awaiting_inspection_qty",
    "lot_code",
]
_LIST_COLUMNS = [
    "number",
    "customer_code",
    "order_reference",
    "status",
    "expected_qty",
    "received_qty",
    "awaiting_inspection_qty",
    "suggested_credit_display",
    "credit_note_number",
]


def _parse_line(spec: str) -> dict[str, Any]:
    """Parse ``SKU:QTY`` or ``SKU:QTY:UNIT_VALUE`` (value like 12.50)."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or not parts[0].strip():
        raise ValidationError(f"--line must look like SKU:QTY or SKU:QTY:UNIT_VALUE, got {spec!r}")
    try:
        qty = int(parts[1])
    except ValueError:
        raise ValidationError(f"--line quantity must be a whole number, got {spec!r}") from None
    value = parse_cents(parts[2], field=f"unit value for {parts[0]}") if len(parts) == 3 else 0
    if value < 0:
        raise ValidationError(f"unit value for {parts[0]} cannot be negative, got {spec!r}")
    return {"sku": parts[0], "qty": qty, "unit_value_cents": value}


def _document(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    return emit_document(
        args,
        payload,
        exclude=("lines",),
        sections=(("Lines", "lines", _LINE_COLUMNS),),
    )


def _authorize(args: argparse.Namespace) -> int:
    payload = returns.authorize_return(
        args.conn,
        customer_code=args.customer,
        lines=[_parse_line(spec) for spec in args.line],
        reason=args.reason,
        order_reference=args.order,
        restock_fee_bp=(
            parse_percent_bp(args.restock_fee_percent, field="restock fee")
            if args.restock_fee_percent is not None
            else 0
        ),
        note=args.note or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _list(args: argparse.Namespace) -> int:
    rows = returns.list_returns(
        args.conn, customer_code=args.customer, status=args.status, limit=args.limit
    )
    return emit_rows(args, rows, _LIST_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    return _document(args, returns.get_return(args.conn, args.number))


def _receive(args: argparse.Namespace) -> int:
    payload = returns.receive_return(
        args.conn,
        args.number,
        sku=args.sku,
        qty=args.qty,
        location_code=args.location,
        actor=args.actor,
    )
    return _document(args, payload)


def _inspect(args: argparse.Namespace) -> int:
    payload = returns_inspection.inspect_return(
        args.conn,
        args.number,
        sku=args.sku,
        disposition=args.disposition,
        qty=args.qty,
        expiry_date=args.expiry,
        to_location_code=args.to,
        reason=args.reason or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _close(args: argparse.Namespace) -> int:
    payload = returns_inspection.close_return(
        args.conn,
        args.number,
        credit_note_number=args.credit_note,
        note=args.note or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _cancel(args: argparse.Namespace) -> int:
    payload = returns_inspection.cancel_return(
        args.conn, args.number, reason=args.reason or "", actor=args.actor
    )
    return _document(args, payload)


def _credit_note(args: argparse.Namespace) -> int:
    payload = returns_inspection.record_credit_note(
        args.conn, args.number, credit_note_number=args.credit_note, actor=args.actor
    )
    return _document(args, payload)


def _report(args: argparse.Namespace) -> int:
    if args.aging:
        report = returns_reports.open_returns_aging(
            args.conn, as_of=args.as_of, customer_code=args.customer
        )
        return emit_report_rows(
            args,
            report,
            report["returns"],
            [
                "number",
                "customer_code",
                "status",
                "age_days",
                "bucket",
                "outstanding_qty",
                "awaiting_inspection_qty",
            ],
        )
    end = args.to or format_date(today_utc())
    start = args.from_date or format_date(today_utc() - timedelta(days=29))
    report = returns_reports.disposition_summary(
        args.conn, start=start, end=end, customer_code=args.customer
    )
    return emit_report_rows(
        args,
        report,
        report["by_customer"],
        ["customer_code", "closed_count", "restocked_qty", "quarantined_qty", "disposed_qty"],
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "returns", "customer returns and RMAs")
    authorize = leaf(leaves, "authorize", "authorize a customer return", _authorize)
    authorize.add_argument("customer")
    authorize.add_argument("--reason", required=True)
    authorize.add_argument("--order", help="shipped order reference to return against")
    authorize.add_argument(
        "--line",
        action="append",
        required=True,
        metavar="SKU:QTY[:UNIT_VALUE]",
        help="return line, repeatable; unit value like 12.50",
    )
    authorize.add_argument("--restock-fee-percent", help="percent, e.g. 10 or 7.5")
    authorize.add_argument("--note")
    listing = leaf(leaves, "list", "list return authorizations", _list)
    listing.add_argument("--customer")
    listing.add_argument("--status")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(leaves, "show", "show one return authorization", _show)
    show.add_argument("number")
    receive = leaf(leaves, "receive", "receive returned units into quarantine", _receive)
    receive.add_argument("number")
    receive.add_argument("sku")
    receive.add_argument("qty", type=int)
    receive.add_argument("--location", required=True, help="quarantine location code")
    inspect = leaf(leaves, "inspect", "disposition received units", _inspect)
    inspect.add_argument("number")
    inspect.add_argument("sku")
    inspect.add_argument("disposition", choices=["restock", "quarantine", "dispose"])
    inspect.add_argument("qty", type=int)
    inspect.add_argument("--expiry", help="expiry date YYYY-MM-DD (restock only)")
    inspect.add_argument("--to", help="putaway location (restock only)")
    inspect.add_argument("--reason", help="required for quarantine/dispose")
    close = leaf(leaves, "close", "close a fully dispositioned return", _close)
    close.add_argument("number")
    close.add_argument("--credit-note", help="billing credit note number issued")
    close.add_argument("--note")
    cancel = leaf(leaves, "cancel", "cancel an unreceived authorization", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason")
    credit = leaf(leaves, "credit-note", "record the issued credit note", _credit_note)
    credit.add_argument("number")
    credit.add_argument("credit_note")
    report = leaf(leaves, "report", "disposition summary or open-RMA aging", _report)
    report.add_argument("--from", dest="from_date", help="period start YYYY-MM-DD")
    report.add_argument("--to", help="period end YYYY-MM-DD (default today)")
    report.add_argument("--customer")
    report.add_argument("--aging", action="store_true", help="open RMAs by age instead")
    report.add_argument("--as-of", help="aging reference date YYYY-MM-DD")
