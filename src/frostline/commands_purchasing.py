"""CLI group: purchasing (suppliers, purchase orders, payables).

Examples:
    frostline purchasing supplier add FILM-CO "Film Co" --terms 45
    frostline purchasing po create FILM-CO --line STRETCH-FILM:100:250 \\
        --line GLOVES-L:50:900 --expected 2026-12-30
    frostline purchasing po approve PO-2026-0001
    frostline purchasing po receive PO-2026-0001 --line 1:60 --line 2:50:2
    frostline purchasing invoice record FILM-CO INV-88 PO-2026-0001 \\
        --issued 2026-12-28 --line 1:60:260 --line 2:50:900
    frostline purchasing invoice pay FILM-CO INV-88 50000
    frostline purchasing report match --variances-only
    frostline purchasing report aging

Line specs: order lines are ``ITEM:QTY:UNIT_CENTS``; receipt lines
are ``LINE_NO:RECEIVED[:REJECTED]``; invoice lines are
``LINE_NO:QTY:UNIT_CENTS`` (use ``0:QTY:UNIT_CENTS`` for a charge
that matches no ordered line, such as freight). Money is cents.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import purchasing
from frostline.command_common import (
    emit_document,
    emit_report_rows,
    emit_result,
    emit_rows,
    group,
    leaf,
)

SUPPLIER_COLUMNS = ["code", "name", "email", "payment_terms_days", "status"]
INVOICE_COLUMNS = [
    "supplier_code",
    "invoice_number",
    "purchase_order_number",
    "status",
    "due_at",
    "total_display",
    "outstanding_cents",
]
MATCH_COLUMNS = [
    "purchase_order_number",
    "line_no",
    "item_code",
    "qty_ordered",
    "qty_received",
    "qty_invoiced",
    "price_variance_cents",
    "status",
]
AGING_COLUMNS = [
    "supplier_code",
    "current",
    "days_1_30",
    "days_31_60",
    "days_61_90",
    "days_90_plus",
    "total_display",
]


def _supplier_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.create_supplier(
            args.conn,
            code=args.code,
            name=args.name,
            email=args.email,
            payment_terms_days=args.terms,
            note=args.note,
            actor=args.actor,
        ),
    )


def _supplier_list(args: argparse.Namespace) -> int:
    rows = purchasing.list_suppliers(
        args.conn, status=args.status, search=args.search, limit=args.limit
    )
    return emit_rows(args, rows, SUPPLIER_COLUMNS)


def _supplier_show(args: argparse.Namespace) -> int:
    return emit_result(args, purchasing.get_supplier(args.conn, args.code))


def _supplier_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.set_supplier_status(args.conn, args.code, status=args.status, actor=args.actor),
    )


def _invoice_record(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.record_supplier_invoice(
            args.conn,
            supplier_code=args.supplier,
            invoice_number=args.invoice_number,
            purchase_order_number=args.purchase_order,
            lines=_invoice_lines(args.line),
            issued_at=args.issued,
            due_at=args.due,
            note=args.note,
            actor=args.actor,
        ),
    )


def _invoice_list(args: argparse.Namespace) -> int:
    rows = purchasing.list_supplier_invoices(
        args.conn,
        supplier_code=args.supplier,
        purchase_order_number=args.purchase_order,
        outstanding_only=args.outstanding,
        limit=args.limit,
    )
    return emit_rows(args, rows, INVOICE_COLUMNS)


def _invoice_show(args: argparse.Namespace) -> int:
    invoice = purchasing.get_supplier_invoice(args.conn, args.supplier, args.invoice_number)
    return emit_document(
        args,
        invoice,
        exclude=("lines",),
        sections=(
            (
                "Lines",
                "lines",
                ["po_line_no", "item_code", "qty", "unit_cents", "amount_cents"],
            ),
        ),
    )


def _invoice_void(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.void_supplier_invoice(
            args.conn, args.supplier, args.invoice_number, reason=args.reason, actor=args.actor
        ),
    )


def _invoice_pay(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.record_supplier_payment(
            args.conn,
            args.supplier,
            args.invoice_number,
            amount_cents=args.amount_cents,
            paid_at=args.paid_at,
            reference=args.reference,
            note=args.note,
            actor=args.actor,
        ),
    )


def _report_match(args: argparse.Namespace) -> int:
    report = purchasing.three_way_match(
        args.conn,
        purchase_order_number=args.purchase_order,
        supplier_code=args.supplier,
        variances_only=args.variances_only,
    )
    return emit_report_rows(args, report, report["lines"], MATCH_COLUMNS)


def _report_aging(args: argparse.Namespace) -> int:
    report = purchasing.payables_aging(args.conn, as_of=args.as_of)
    return emit_report_rows(args, report, report["suppliers"], AGING_COLUMNS)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "purchasing", "suppliers, purchase orders, payables")
    _register_suppliers(leaves)
    _register_orders(leaves)
    _register_invoices(leaves)
    report = group(leaves, "report", "three-way match and payables aging")
    match = leaf(report, "match", "ordered vs received vs invoiced", _report_match)
    match.add_argument("--purchase-order", help="limit to one purchase order number")
    match.add_argument("--supplier", help="limit to one supplier code")
    match.add_argument("--variances-only", action="store_true", help="hide matched lines")
    aging = leaf(report, "aging", "outstanding payables by days past due", _report_aging)
    aging.add_argument("--as-of", help="aging date, YYYY-MM-DD (default today)")


from frostline.purchasing_cli_orders import PO_COLUMNS as PO_COLUMNS  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_add_line as _po_add_line  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_approve as _po_approve  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_cancel as _po_cancel  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_create as _po_create  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_list as _po_list  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_receive as _po_receive  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_remove_line as _po_remove_line  # noqa: E402, PLC0414
from frostline.purchasing_cli_orders import _po_show as _po_show  # noqa: E402, PLC0414
from frostline.purchasing_cli_register import (  # noqa: E402
    _register_invoices,
    _register_orders,
    _register_suppliers,
)
from frostline.purchasing_line_specs import _invoice_lines  # noqa: E402
from frostline.purchasing_line_specs import _order_lines as _order_lines  # noqa: E402, PLC0414
from frostline.purchasing_line_specs import _parse_int as _parse_int  # noqa: E402, PLC0414
from frostline.purchasing_line_specs import _receipt_lines as _receipt_lines  # noqa: E402, PLC0414
