"""Payables handlers for snapshot import (format version 10).

Supplier invoices keyed by supplier and the supplier's own
number, their lines by position inside the invoice, and payments
consumed one-for-one like other append-only ledgers. Split from
:mod:`frostline.interchange_import_purchasing` at the payables
seam, the same way the service splits. A void invoice is
terminal: an identical re-import converges, any rewrite is
refused, and new lines or payments cannot land under a
pre-existing void invoice (restoring finished history into a
fresh database still works, because the invoice arrives in the
same document).

Validation mirrors the purchasing service: an invoice bills an
order of its own supplier that was approved at some point,
payments never exceed the invoice total, and a void invoice
holds no payments. Orders and invoices this import created are
re-judged after their children land: line receipt totals must
match the receipt ledger, the order status must match its
coverage, and an invoice must carry at least one line.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _consumed_existing,
    _date,
    _existing_row,
    _field_upsert,
    _guard_child,
    _history_field_upsert,
    _int,
    _opt_timestamp,
    _text,
    _timestamp,
)
from frostline.interchange_import_purchasing import (
    _check_line_amount,
    _order_parent,
    _qty,
    _supplier_parent,
    _unit_cents,
)
from frostline.purchasing import MAX_QTY
from frostline.validation import optional_text, require_int_range, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_MAX_PAYMENT_CENTS = MAX_QTY * 1000


def _invoice_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    supplier = _supplier_parent(imp, row)
    number = require_text(_text(row, "invoice_number"), field="invoice number", max_length=64)
    invoice = imp.conn.execute(
        "SELECT * FROM supplier_invoices WHERE supplier_id = ? AND invoice_number = ?",
        (int(supplier["id"]), number),
    ).fetchone()
    if invoice is None:
        raise NotFoundError("supplier invoice", f"{supplier['code']}:{number}")
    return invoice


def _guard_void_invoice(
    existing_row: Any, *, label: str, fields: tuple[str, ...], values: tuple[Any, ...]
) -> Any:
    """A before_update refusing to rewrite a void supplier invoice."""

    def before_update() -> None:
        if existing_row is None:  # upsert only updates existing rows
            raise DatabaseError(f"{label} update lost its existing row")
        if str(existing_row["voided_at"]) and values != tuple(
            existing_row[field] for field in fields
        ):
            raise StateError(f"{label} is void; snapshot import cannot modify or reopen it")

    return before_update


def import_supplier_invoices(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "purchase_order_id",
        "issued_at",
        "due_at",
        "note",
        "voided_at",
        "void_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        supplier = _supplier_parent(imp, row)
        number = require_text(_text(row, "invoice_number"), field="invoice number", max_length=64)
        order = _order_parent(imp, row)
        if int(order["supplier_id"]) != int(supplier["id"]):
            raise ValidationError(
                f"purchase order {order['number']} does not belong to supplier {supplier['code']}"
            )
        if str(order["status"]) == "draft":
            raise StateError(
                f"purchase order {order['number']} is draft; only approved orders can be invoiced"
            )
        issued_at = _date(row, "issued_at")
        due_at = _date(row, "due_at")
        if due_at < issued_at:
            raise ValidationError(f"invoice {number} due {due_at} before issued {issued_at}")
        voided_at = _opt_timestamp(row, "voided_at")
        void_reason = optional_text(_text(row, "void_reason"), field="void reason")
        if void_reason and not voided_at:
            raise ValidationError(f"invoice {number} carries a void reason but is not void")
        values = (
            int(order["id"]),
            issued_at,
            due_at,
            optional_text(_text(row, "note"), field="note"),
            voided_at,
            void_reason,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM supplier_invoices WHERE supplier_id = ? AND invoice_number = ?",
            (int(supplier["id"]), number),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _field_upsert(
            imp,
            "supplier_invoices",
            f"{supplier['code']}:{number}",
            existing,
            table="supplier_invoices",
            fields=fields,
            values=values,
            insert_prefix=("supplier_id", "invoice_number"),
            insert_suffix=("created_at",),
            insert_split=4,
            insert_values=(
                int(supplier["id"]),
                number,
                *values[:4],
                _timestamp(row, "created_at"),
                *values[4:],
            ),
            before_update=_guard_void_invoice(
                existing_row,
                label=f"supplier invoice {supplier['code']}:{number}",
                fields=fields,
                values=values,
            ),
        )

    imp._each("supplier_invoices", rows, handle)


def import_supplier_invoice_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("purchase_order_line_id", "description", "qty", "unit_cents")

    def handle(row: dict[str, Any]) -> None:
        invoice = _invoice_parent(imp, row)
        index = _qty(row, "line_index", minimum=0, maximum=1_000_000)
        line_no = _qty(row, "purchase_order_line_no", minimum=0, maximum=1_000_000)
        order_line_id: int | None = None
        if line_no:
            line = imp.conn.execute(
                "SELECT * FROM purchase_order_lines WHERE purchase_order_id = ? AND line_no = ?",
                (int(invoice["purchase_order_id"]), line_no),
            ).fetchone()
            if line is None:
                raise NotFoundError(
                    "purchase order line", f"invoice {invoice['invoice_number']}:{line_no}"
                )
            order_line_id = int(line["id"])
        qty = _qty(row, "qty")
        unit_cents = _unit_cents(row)
        _check_line_amount(f"invoice {invoice['invoice_number']} line {index}", qty, unit_cents)
        values = (
            order_line_id,
            optional_text(_text(row, "description"), field="description"),
            qty,
            unit_cents,
        )
        candidates = imp.conn.execute(
            "SELECT * FROM supplier_invoice_lines WHERE supplier_invoice_id = ? ORDER BY id",
            (int(invoice["id"]),),
        ).fetchall()
        existing_row = candidates[index] if index < len(candidates) else None
        _guard_child(
            imp,
            parent_entity="supplier_invoices",
            parent_key=f"{_text(row, 'supplier_code').strip().upper()}:{invoice['invoice_number']}",
            parent_status="void" if str(invoice["voided_at"]) else "open",
            terminal_statuses=("void",),
            label=f"supplier invoice {invoice['invoice_number']} is void",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _history_field_upsert(
            imp,
            "supplier_invoice_lines",
            f"{invoice['invoice_number']}#{index}",
            existing_row,
            table="supplier_invoice_lines",
            fields=fields,
            values=values,
            insert_prefix=("supplier_invoice_id",),
            insert_values=(int(invoice["id"]), *values),
            label=f"invoice line {invoice['invoice_number']}#{index}",
        )

    imp._each("supplier_invoice_lines", rows, handle)


def import_supplier_payments(imp: _Importer, rows: list[Any]) -> None:
    fields = ("paid_at", "amount_cents", "reference", "note", "actor")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        invoice = _invoice_parent(imp, row)
        values = (
            _date(row, "paid_at"),
            require_int_range(
                _int(row, "amount_cents"),
                field="amount cents",
                minimum=1,
                maximum=_MAX_PAYMENT_CENTS,
            ),
            optional_text(_text(row, "reference"), field="reference", max_length=100),
            optional_text(_text(row, "note"), field="note"),
            optional_text(_text(row, "actor"), field="actor", max_length=200),
        )
        created_at = _timestamp(row, "created_at")
        candidates = imp.conn.execute(
            "SELECT * FROM supplier_payments WHERE supplier_invoice_id = ? "
            "AND paid_at = ? AND amount_cents = ? AND reference = ? "
            "AND note = ? AND actor = ? AND created_at = ? ORDER BY id",
            (int(invoice["id"]), *values, created_at),
        ).fetchall()
        existing_row = _consumed_existing(
            consumed, (int(invoice["id"]), *values, created_at), candidates
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if str(invoice["voided_at"]) and existing is None:
            raise StateError(
                f"supplier invoice {invoice['invoice_number']} is void; it cannot be paid"
            )
        _history_field_upsert(
            imp,
            "supplier_payments",
            f"{invoice['invoice_number']}@{values[0]}:{values[1]}",
            existing_row,
            table="supplier_payments",
            fields=fields,
            values=values,
            insert_prefix=("supplier_invoice_id",),
            insert_suffix=("created_at",),
            insert_values=(int(invoice["id"]), *values, created_at),
            label=f"payment on invoice {invoice['invoice_number']}",
        )

    imp._each("supplier_payments", rows, handle)


def validate_purchasing_coherence(imp: _Importer, orders: list[Any], invoices: list[Any]) -> None:
    """Re-judge orders and invoices this import created.

    Receipt totals on each order line must match the receipt
    ledger, the order status must match its coverage (approved
    before anything arrives, partially received until every line
    is covered, received once all are), an invoice must carry a
    line, and its payments must not exceed its total.
    """
    _validate_created_orders(imp, orders)
    _validate_created_invoices(imp, invoices)


def _validate_created_orders(imp: _Importer, orders: list[Any]) -> None:
    for row in orders:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("purchase_orders", number):
            continue
        order = _existing_row(imp.conn, "purchase_orders", "number", number)
        if order is None:
            continue
        lines = imp.conn.execute(
            "SELECT ln.*, COALESCE(SUM(rl.qty_received), 0) AS ledger_received, "
            "COALESCE(SUM(rl.qty_rejected), 0) AS ledger_rejected "
            "FROM purchase_order_lines ln "
            "LEFT JOIN purchase_receipt_lines rl "
            "ON rl.purchase_order_line_id = ln.id "
            "WHERE ln.purchase_order_id = ? GROUP BY ln.id ORDER BY ln.line_no",
            (int(order["id"]),),
        ).fetchall()
        status = str(order["status"])
        if status != "draft" and not lines:
            imp.errors.append(
                {
                    "entity": "purchase_orders",
                    "key": number,
                    "error": f"purchase order {number} is {status} but has no lines",
                }
            )
        for line in lines:
            if int(line["qty_received"]) != int(line["ledger_received"]) or int(
                line["qty_rejected"]
            ) != int(line["ledger_rejected"]):
                imp.errors.append(
                    {
                        "entity": "purchase_order_lines",
                        "key": f"{number}:{line['line_no']}",
                        "error": f"order {number} line {line['line_no']} receipt totals "
                        "disagree with the receipt ledger",
                    }
                )
        if status in ("approved", "partially_received", "received") and lines:
            covered = all(int(line["qty_received"]) >= int(line["qty_ordered"]) for line in lines)
            arrived = any(
                int(line["qty_received"]) + int(line["qty_rejected"]) > 0 for line in lines
            )
            expected = "received" if covered else "partially_received" if arrived else "approved"
            if status != expected:
                imp.errors.append(
                    {
                        "entity": "purchase_orders",
                        "key": number,
                        "error": f"purchase order {number} is {status} but its "
                        f"coverage says {expected}",
                    }
                )


def _validate_created_invoices(imp: _Importer, invoices: list[Any]) -> None:
    for row in invoices:
        if not isinstance(row, dict):
            continue
        supplier_code = _text(row, "supplier_code").strip().upper()
        number = _text(row, "invoice_number").strip()
        key = f"{supplier_code}:{number}"
        if not number or not imp.was_created("supplier_invoices", key):
            continue
        invoice = imp.conn.execute(
            "SELECT i.* FROM supplier_invoices i "
            "JOIN suppliers s ON s.id = i.supplier_id "
            "WHERE s.code = ? AND i.invoice_number = ?",
            (supplier_code, number),
        ).fetchone()
        if invoice is None:
            continue
        totals = imp.conn.execute(
            "SELECT (SELECT COUNT(*) FROM supplier_invoice_lines "
            "WHERE supplier_invoice_id = ?) AS line_count, "
            "(SELECT COALESCE(SUM(qty * unit_cents), 0) "
            "FROM supplier_invoice_lines WHERE supplier_invoice_id = ?) AS total, "
            "(SELECT COALESCE(SUM(amount_cents), 0) FROM supplier_payments "
            "WHERE supplier_invoice_id = ?) AS paid",
            (int(invoice["id"]), int(invoice["id"]), int(invoice["id"])),
        ).fetchone()
        if totals is None:
            continue
        if int(totals["line_count"]) == 0:
            imp.errors.append(
                {
                    "entity": "supplier_invoices",
                    "key": key,
                    "error": f"supplier invoice {key} has no lines",
                }
            )
        if int(totals["paid"]) > int(totals["total"]):
            imp.errors.append(
                {
                    "entity": "supplier_payments",
                    "key": key,
                    "error": f"payments on supplier invoice {key} exceed its total",
                }
            )
