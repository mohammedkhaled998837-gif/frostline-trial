"""Supplier invoice lookup, totals, presentation, and line cleaning.

Split from :mod:`frostline.purchasing_invoices` at the presentation
seam; the names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any, cast

from frostline.errors import NotFoundError, ValidationError
from frostline.money import format_cents
from frostline.purchasing import MAX_LINES, _line_amount, _qty, _unit_cents
from frostline.purchasing_suppliers import _supplier_row
from frostline.validation import optional_text, require_positive_int, require_text


def _invoice_row(conn: sqlite3.Connection, supplier_code: str, invoice_number: str) -> sqlite3.Row:
    supplier = _supplier_row(conn, supplier_code)
    cleaned = require_text(invoice_number, field="invoice number", max_length=64)
    row = conn.execute(
        "SELECT i.*, s.code AS supplier_code, po.number AS purchase_order_number "
        "FROM supplier_invoices i JOIN suppliers s ON s.id = i.supplier_id "
        "JOIN purchase_orders po ON po.id = i.purchase_order_id "
        "WHERE i.supplier_id = ? AND i.invoice_number = ?",
        (int(supplier["id"]), cleaned),
    ).fetchone()
    if row is None:
        raise NotFoundError("supplier invoice", f"{supplier['code']}:{cleaned}")
    return cast(sqlite3.Row, row)


def _invoice_totals(conn: sqlite3.Connection, invoice_id: int) -> tuple[int, int]:
    total = conn.execute(
        "SELECT COALESCE(SUM(qty * unit_cents), 0) AS t FROM supplier_invoice_lines "
        "WHERE supplier_invoice_id = ?",
        (invoice_id,),
    ).fetchone()["t"]
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS t FROM supplier_payments "
        "WHERE supplier_invoice_id = ?",
        (invoice_id,),
    ).fetchone()["t"]
    return int(total), int(paid)


def _present_invoice(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    lines = conn.execute(
        "SELECT il.*, pol.line_no AS po_line_no, pol.item_code AS item_code "
        "FROM supplier_invoice_lines il "
        "LEFT JOIN purchase_order_lines pol ON pol.id = il.purchase_order_line_id "
        "WHERE il.supplier_invoice_id = ? ORDER BY il.id",
        (int(row["id"]),),
    ).fetchall()
    total, paid = _invoice_totals(conn, int(row["id"]))
    if row["voided_at"]:
        status = "void"
    elif paid >= total:
        status = "paid"
    elif paid > 0:
        status = "partially_paid"
    else:
        status = "open"
    return {
        "supplier_code": row["supplier_code"],
        "invoice_number": row["invoice_number"],
        "purchase_order_number": row["purchase_order_number"],
        "status": status,
        "issued_at": row["issued_at"],
        "due_at": row["due_at"],
        "lines": [
            {
                "po_line_no": int(line["po_line_no"]) if line["po_line_no"] else None,
                "item_code": line["item_code"] or "",
                "description": line["description"],
                "qty": int(line["qty"]),
                "unit_cents": int(line["unit_cents"]),
                "amount_cents": int(line["qty"]) * int(line["unit_cents"]),
            }
            for line in lines
        ],
        "total_cents": total,
        "total_display": format_cents(total),
        "paid_cents": paid,
        "outstanding_cents": 0 if status == "void" else total - paid,
        "note": row["note"],
        "created_at": row["created_at"],
        "voided_at": row["voided_at"],
        "void_reason": row["void_reason"],
    }


def _clean_invoice_lines(
    lines: Sequence[Mapping[str, Any]],
) -> list[tuple[int | None, str, int, int]]:
    if lines is None or isinstance(lines, (str, bytes, Mapping)) or not lines:
        raise ValidationError("a supplier invoice needs at least one line")
    if len(lines) > MAX_LINES:
        raise ValidationError(f"too many invoice lines (limit {MAX_LINES})")
    entries: list[tuple[int | None, str, int, int]] = []
    for raw in lines:
        if not isinstance(raw, Mapping):
            raise ValidationError(f"invoice line must be a mapping, got {raw!r}")
        line_no = raw.get("line_no")
        cleaned_no = require_positive_int(line_no, field="line_no") if line_no is not None else None
        description = optional_text(raw.get("description"), field="description")
        qty = _qty(raw.get("qty", 0))
        unit = _unit_cents(raw.get("unit_cents", 0))
        _line_amount(qty, unit)
        entries.append((cleaned_no, description, qty, unit))
    return entries
