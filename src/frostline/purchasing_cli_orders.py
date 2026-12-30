"""CLI leaf handlers for purchasing purchase orders.

Split from :mod:`frostline.commands_purchasing` (which owns the
supplier, invoice, and report leaf handlers) so each module stays
reviewable.
"""

from __future__ import annotations

import argparse

from frostline import purchasing
from frostline.command_common import emit_document, emit_result, emit_rows
from frostline.purchasing_line_specs import _order_lines, _receipt_lines

PO_COLUMNS = ["number", "supplier_code", "status", "expected_at", "total_display"]


def _po_create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.create_purchase_order(
            args.conn,
            supplier_code=args.supplier,
            lines=_order_lines(args.line),
            expected_at=args.expected,
            note=args.note,
            actor=args.actor,
        ),
    )


def _po_list(args: argparse.Namespace) -> int:
    rows = purchasing.list_purchase_orders(
        args.conn, status=args.status, supplier_code=args.supplier, limit=args.limit
    )
    return emit_rows(args, rows, PO_COLUMNS)


def _po_show(args: argparse.Namespace) -> int:
    order = purchasing.get_purchase_order(args.conn, args.number)
    return emit_document(
        args,
        order,
        exclude=("lines",),
        sections=(
            (
                "Lines",
                "lines",
                [
                    "line_no",
                    "item_code",
                    "qty_ordered",
                    "qty_received",
                    "unit_cents",
                    "amount_cents",
                ],
            ),
        ),
    )


def _po_add_line(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.add_order_line(
            args.conn,
            args.number,
            item_code=args.item,
            qty=args.qty,
            unit_cents=args.unit_cents,
            description=args.description,
            actor=args.actor,
        ),
    )


def _po_remove_line(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.remove_order_line(args.conn, args.number, args.line_no, actor=args.actor),
    )


def _po_approve(args: argparse.Namespace) -> int:
    return emit_result(
        args, purchasing.approve_purchase_order(args.conn, args.number, actor=args.actor)
    )


def _po_cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.cancel_purchase_order(
            args.conn, args.number, reason=args.reason, actor=args.actor
        ),
    )


def _po_receive(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        purchasing.receive_purchase_order(
            args.conn,
            args.number,
            lines=_receipt_lines(args.line),
            at=args.at,
            reference=args.reference,
            note=args.note,
            actor=args.actor,
        ),
    )
