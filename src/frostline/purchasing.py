"""Suppliers, purchase orders, receiving, and supplier payables.

Consumables purchasing: film, gloves, refrigerant, labels. Lines name
an item code as data and never touch customer lots or locations;
money is exact integer cents and every state check runs inside the
write transaction, like the rest of the codebase.

Lifecycle: a purchase order is drafted (lines editable), approved
(lines frozen), then received against in as many deliveries as
arrive — ``partially_received`` until every line's received quantity
covers what was ordered, then ``received``. Over-receipt is recorded
and flagged as variance rather than refused; rejected units never
satisfy the order. Cancellation is for orders nothing has arrived
against yet.

Supplier invoices bill a purchase order line by line, so the
three-way match (ordered / received / invoiced) in
:mod:`frostline.purchasing_reports` can show quantity and price
variance before payment. Payments accumulate; outstanding is derived.

A supplier under an active quality hold takes no new orders: the
register's fence is consulted inside the creation transaction (and
again at approval, in
:mod:`frostline.purchasing_lifecycle`), before any write.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.purchasing_schema import require_purchasing_schema
from frostline.purchasing_suppliers import (
    SUPPLIER_STATUSES,
    _supplier_row,
    create_supplier,
    get_supplier,
    list_suppliers,
    set_supplier_status,
)
from frostline.supplierhold import refuse_if_on_quality_hold
from frostline.timeutil import format_date, now_ts
from frostline.validation import optional_text, require_date, require_positive_int

__all__ = [
    "PO_STATUSES",
    "SUPPLIER_STATUSES",
    "add_order_line",
    "approve_purchase_order",
    "cancel_purchase_order",
    "create_purchase_order",
    "create_supplier",
    "get_purchase_order",
    "get_supplier",
    "get_supplier_invoice",
    "list_purchase_orders",
    "list_supplier_invoices",
    "list_suppliers",
    "payables_aging",
    "receive_purchase_order",
    "record_supplier_invoice",
    "record_supplier_payment",
    "remove_order_line",
    "set_supplier_status",
    "three_way_match",
    "void_supplier_invoice",
]

_audit = audit.entity_recorder("purchase_order", "purchasing.order")


def create_purchase_order(
    conn: sqlite3.Connection,
    *,
    supplier_code: str,
    lines: Sequence[Mapping[str, Any]] = (),
    expected_at: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Draft a purchase order, optionally with its first lines."""
    require_purchasing_schema(conn)
    if lines is None or isinstance(lines, (str, bytes, Mapping)):
        raise ValidationError("order lines must be a sequence of mappings")
    if len(lines) > MAX_LINES:
        raise ValidationError(f"too many order lines (limit {MAX_LINES})")
    cleaned_lines = [_clean_order_line(raw) for raw in lines]
    expected = (
        format_date(require_date(expected_at, field="expected_at"))
        if expected_at is not None
        else ""
    )
    cleaned_note = optional_text(note, field="note")
    with transaction(conn):
        supplier = _supplier_row(conn, supplier_code)
        if supplier["status"] != "active":
            raise StateError(f"supplier {supplier['code']} is closed; reopen it before ordering")
        refuse_if_on_quality_hold(conn, str(supplier["code"]))
        number = next_document_number(conn, prefix="PO", table="purchase_orders")
        cursor = conn.execute(
            "INSERT INTO purchase_orders (number, supplier_id, expected_at, note, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (number, int(supplier["id"]), expected, cleaned_note, now_ts()),
        )
        po_id = int(cursor.lastrowid or 0)
        for line_no, (item, description, qty, unit) in enumerate(cleaned_lines, start=1):
            conn.execute(
                "INSERT INTO purchase_order_lines (purchase_order_id, line_no, item_code, "
                "description, qty_ordered, unit_cents) VALUES (?, ?, ?, ?, ?, ?)",
                (po_id, line_no, item, description, qty, unit),
            )
        _audit(
            conn,
            actor,
            "create",
            number,
            {"supplier_code": supplier["code"], "lines": len(cleaned_lines)},
        )
    return get_purchase_order(conn, number)


def add_order_line(
    conn: sqlite3.Connection,
    number: str,
    *,
    item_code: str,
    qty: int,
    unit_cents: int,
    description: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Append a line to a draft order; approved lines are frozen."""
    require_purchasing_schema(conn)
    item, cleaned_description, cleaned_qty, unit = _clean_order_line(
        {"item_code": item_code, "description": description, "qty": qty, "unit_cents": unit_cents}
    )
    with transaction(conn):
        row = _po_row(conn, number)
        if row["status"] != "draft":
            raise StateError(f"purchase order {row['number']} is {row['status']}; lines are frozen")
        if len(_po_lines(conn, int(row["id"]))) >= MAX_LINES:
            raise ValidationError(f"too many order lines (limit {MAX_LINES})")
        # Line numbers are never reused, even after removing the
        # highest line: the audit ledger remembers every number the
        # order has carried (initial lines, adds, and removes).
        next_no = conn.execute(
            "SELECT COALESCE(MAX(n), 0) + 1 AS n FROM ("
            "SELECT MAX(line_no) AS n FROM purchase_order_lines "
            "WHERE purchase_order_id = ? "
            "UNION ALL SELECT MAX(CAST(json_extract(detail, '$.lines') AS INTEGER)) "
            "FROM audit_log WHERE entity = 'purchase_order' AND entity_id = ? "
            "AND action = 'purchasing.order.create' "
            "UNION ALL SELECT MAX(CAST(json_extract(detail, '$.line_no') AS INTEGER)) "
            "FROM audit_log WHERE entity = 'purchase_order' AND entity_id = ? "
            "AND action IN ('purchasing.order.line_add', "
            "'purchasing.order.line_remove'))",
            (int(row["id"]), row["number"], row["number"]),
        ).fetchone()["n"]
        conn.execute(
            "INSERT INTO purchase_order_lines (purchase_order_id, line_no, item_code, "
            "description, qty_ordered, unit_cents) VALUES (?, ?, ?, ?, ?, ?)",
            (int(row["id"]), int(next_no), item, cleaned_description, cleaned_qty, unit),
        )
        _audit(
            conn,
            actor,
            "line_add",
            row["number"],
            {"line_no": int(next_no), "item_code": item, "qty": cleaned_qty},
        )
    return get_purchase_order(conn, number)


def remove_order_line(
    conn: sqlite3.Connection, number: str, line_no: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Remove a line from a draft order. Line numbers are not reused."""
    require_purchasing_schema(conn)
    cleaned_no = require_positive_int(line_no, field="line_no")
    with transaction(conn):
        row = _po_row(conn, number)
        if row["status"] != "draft":
            raise StateError(f"purchase order {row['number']} is {row['status']}; lines are frozen")
        cursor = conn.execute(
            "DELETE FROM purchase_order_lines WHERE purchase_order_id = ? AND line_no = ?",
            (int(row["id"]), cleaned_no),
        )
        if cursor.rowcount == 0:
            raise NotFoundError("purchase order line", f"{row['number']}:{cleaned_no}")
        _audit(conn, actor, "line_remove", row["number"], {"line_no": cleaned_no})
    return get_purchase_order(conn, number)


# Order helpers/reads live in ``purchasing_orders`` (split for size);
# re-exported first because the invoice/receiving/report modules
# below import several of these names from this module.
from frostline.purchasing_orders import (  # noqa: E402, I001  (re-exported)
    PO_STATUSES,
    get_purchase_order,
    list_purchase_orders,
)
from frostline.purchasing_orders import MAX_LINE_CENTS as MAX_LINE_CENTS  # noqa: E402, PLC0414
from frostline.purchasing_orders import MAX_LINES as MAX_LINES  # noqa: E402, PLC0414
from frostline.purchasing_orders import MAX_QTY as MAX_QTY  # noqa: E402, PLC0414
from frostline.purchasing_orders import MAX_UNIT_CENTS as MAX_UNIT_CENTS  # noqa: E402, PLC0414
from frostline.purchasing_orders import _clean_order_line as _clean_order_line  # noqa: E402, PLC0414
from frostline.purchasing_orders import _line_amount as _line_amount  # noqa: E402, PLC0414
from frostline.purchasing_orders import _po_lines as _po_lines  # noqa: E402, PLC0414
from frostline.purchasing_orders import _po_row as _po_row  # noqa: E402, PLC0414
from frostline.purchasing_orders import _present_line as _present_line  # noqa: E402, PLC0414
from frostline.purchasing_orders import _present_po as _present_po  # noqa: E402, PLC0414
from frostline.purchasing_orders import _qty as _qty  # noqa: E402, PLC0414
from frostline.purchasing_orders import _unit_cents as _unit_cents  # noqa: E402, PLC0414
from frostline.purchasing_invoices import (  # noqa: E402  (re-exported)
    get_supplier_invoice,
    list_supplier_invoices,
    record_supplier_invoice,
    record_supplier_payment,
    void_supplier_invoice,
)
from frostline.purchasing_lifecycle import (  # noqa: E402  (re-exported)
    approve_purchase_order,
    cancel_purchase_order,
)
from frostline.purchasing_receiving import receive_purchase_order  # noqa: E402  (re-exported)
from frostline.purchasing_reports import (  # noqa: E402  (re-exported)
    payables_aging,
    three_way_match,
)
