"""Supplier invoices and payments against purchase orders.

Split from :mod:`frostline.purchasing` at the payables seam; the
public names are re-exported there so callers keep one import.

An invoice bills one purchase order line by line. Recording it does
not require the goods to have arrived — suppliers invoice on shipment
all the time — but the three-way match report shows exactly how far
invoiced quantities and prices run ahead of what was ordered and
received. Payments accumulate against the invoice and may not exceed
its total; voiding is refused once money has moved.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.purchasing import _po_lines, _po_row
from frostline.purchasing_schema import require_purchasing_schema
from frostline.purchasing_suppliers import _supplier_row
from frostline.timeutil import add_days, format_date, now_ts
from frostline.validation import (
    optional_text,
    pagination_params,
    require_code,
    require_date,
    require_text,
    where_clause,
)


def record_supplier_invoice(
    conn: sqlite3.Connection,
    *,
    supplier_code: str,
    invoice_number: str,
    purchase_order_number: str,
    lines: Sequence[Mapping[str, Any]],
    issued_at: str,
    due_at: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record a supplier invoice billing one purchase order.

    Each line names a purchase-order ``line_no`` (or omits it for a
    charge that matches no ordered line, such as freight), a
    quantity, and the invoiced unit price in cents. The due date
    defaults to the supplier's payment terms from the issue date.
    """
    require_purchasing_schema(conn)
    entries = _clean_invoice_lines(lines)
    cleaned_number = require_text(invoice_number, field="invoice number", max_length=64)
    issued = require_date(issued_at, field="issued_at")
    cleaned_note = optional_text(note, field="note")
    with transaction(conn):
        supplier = _supplier_row(conn, supplier_code)
        order = _po_row(conn, purchase_order_number)
        if int(order["supplier_id"]) != int(supplier["id"]):
            raise ConflictError(
                f"purchase order {order['number']} belongs to {order['supplier_code']}, "
                f"not {supplier['code']}"
            )
        if order["status"] in ("draft", "cancelled"):
            raise StateError(
                f"purchase order {order['number']} is {order['status']}; "
                "only approved orders can be invoiced"
            )
        if conn.execute(
            "SELECT 1 FROM supplier_invoices WHERE supplier_id = ? AND invoice_number = ?",
            (int(supplier["id"]), cleaned_number),
        ).fetchone():
            raise ConflictError(
                f"supplier {supplier['code']} invoice already recorded: {cleaned_number}"
            )
        by_no = {int(line["line_no"]): line for line in _po_lines(conn, int(order["id"]))}
        for line_no, _description, _qty_value, _unit in entries:
            if line_no is not None and line_no not in by_no:
                raise NotFoundError("purchase order line", f"{order['number']}:{line_no}")
        if due_at is not None:
            due = require_date(due_at, field="due_at")
        else:
            try:
                due = add_days(issued, int(supplier["payment_terms_days"]))
            except OverflowError:
                raise ValidationError("invoice due date is beyond the calendar") from None
        if due < issued:
            raise ValidationError(
                f"due_at {format_date(due)} is before issued_at {format_date(issued)}"
            )
        cursor = conn.execute(
            "INSERT INTO supplier_invoices (supplier_id, purchase_order_id, invoice_number, "
            "issued_at, due_at, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(supplier["id"]),
                int(order["id"]),
                cleaned_number,
                format_date(issued),
                format_date(due),
                cleaned_note,
                now_ts(),
            ),
        )
        invoice_id = int(cursor.lastrowid or 0)
        for line_no, description, qty, unit in entries:
            conn.execute(
                "INSERT INTO supplier_invoice_lines (supplier_invoice_id, "
                "purchase_order_line_id, description, qty, unit_cents) VALUES (?, ?, ?, ?, ?)",
                (
                    invoice_id,
                    int(by_no[line_no]["id"]) if line_no is not None else None,
                    description,
                    qty,
                    unit,
                ),
            )
        total = sum(qty * unit for _n, _d, qty, unit in entries)
        audit.record(
            conn,
            actor=actor,
            action="purchasing.invoice.record",
            entity="supplier_invoice",
            entity_id=f"{supplier['code']}:{cleaned_number}",
            detail={
                "purchase_order_number": order["number"],
                "total_cents": total,
                "due_at": format_date(due),
            },
        )
    return get_supplier_invoice(conn, supplier_code, cleaned_number)


def list_supplier_invoices(
    conn: sqlite3.Connection,
    *,
    supplier_code: str | None = None,
    purchase_order_number: str | None = None,
    outstanding_only: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_purchasing_schema(conn)
    if not isinstance(outstanding_only, bool):
        raise ValidationError(f"outstanding_only must be true or false, got {outstanding_only!r}")
    clauses: list[str] = []
    params: list[object] = []
    if supplier_code is not None:
        clauses.append("s.code = ?")
        params.append(require_code(supplier_code, field="supplier code"))
    if purchase_order_number is not None:
        clauses.append("po.number = ?")
        params.append(require_text(purchase_order_number, field="purchase order number").upper())
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT i.*, s.code AS supplier_code, po.number AS purchase_order_number "  # noqa: S608  # noqa: S608
        "FROM supplier_invoices i JOIN suppliers s ON s.id = i.supplier_id "
        f"JOIN purchase_orders po ON po.id = i.purchase_order_id {where} "
        "ORDER BY i.due_at, i.id LIMIT ? OFFSET ?",
        (*params, *pagination_params(limit, offset)),
    ).fetchall()
    presented = [_present_invoice(conn, row) for row in rows]
    if outstanding_only:
        presented = [inv for inv in presented if inv["outstanding_cents"] > 0]
    return presented


# Invoice lookup, totals, presentation, and line cleaning live in
# purchasing_invoice_common (split for size); re-exported here so
# callers see one supplier-invoice module.
from frostline.purchasing_invoice_common import (  # noqa: E402
    _clean_invoice_lines,
    _present_invoice,
)
from frostline.purchasing_invoice_common import _invoice_row as _invoice_row  # noqa: E402, PLC0414
from frostline.purchasing_invoice_common import (  # noqa: E402
    _invoice_totals as _invoice_totals,  # noqa: PLC0414
)

# Invoice lookup, voiding, and payments live in
# purchasing_invoices_settlement (split for size); re-exported here
# so callers see one supplier-invoice module. Imported at the bottom,
# after purchasing_invoice_common, which it depends on.
from frostline.purchasing_invoices_settlement import (  # noqa: E402
    get_supplier_invoice as get_supplier_invoice,  # noqa: PLC0414
)
from frostline.purchasing_invoices_settlement import (  # noqa: E402
    record_supplier_payment as record_supplier_payment,  # noqa: PLC0414
)
from frostline.purchasing_invoices_settlement import (  # noqa: E402
    void_supplier_invoice as void_supplier_invoice,  # noqa: PLC0414
)
