"""Purchasing handlers for snapshot import (format version 10).

Suppliers are keyed by code, purchase orders by number and their
lines by line number, receipts by order and their position inside
it, supplier invoices by supplier and the supplier's own number
and their lines by position, and payments consumed one-for-one
like other append-only ledgers. A closed supplier, a cancelled
order, and a void invoice are terminal: an identical re-import
converges, any rewrite is refused, and new children cannot land
under a pre-existing finished parent (restoring finished history
into a fresh database still works, because the parent arrives in
the same document). Order lines freeze once the order leaves
draft, exactly as the service freezes them.

Validation mirrors the purchasing service: money is exact cents
under the same caps, an invoice bills an order of its own
supplier that was approved at some point, payments never exceed
the invoice total, and a void invoice holds no payments. Orders
and invoices this import created are re-judged after their
children land: line receipt totals must match the receipt ledger,
the order status must match its coverage, and an invoice must
carry at least one line.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _field_upsert,
    _guard_child,
    _guard_numbered_parent,
    _history_field_upsert,
    _int,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.purchasing import MAX_LINE_CENTS, MAX_QTY, MAX_UNIT_CENTS, PO_STATUSES
from frostline.purchasing_suppliers import SUPPLIER_STATUSES
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_MAX_CUMULATIVE_QTY = 100_000_000
_MAX_PAYMENT_CENTS = MAX_QTY * 1000


def _qty(row: dict[str, Any], field: str, *, minimum: int = 1, maximum: int = MAX_QTY) -> int:
    return require_int_range(
        _int(row, field), field=field.replace("_", " "), minimum=minimum, maximum=maximum
    )


def _unit_cents(row: dict[str, Any]) -> int:
    return require_int_range(
        _int(row, "unit_cents"), field="unit cents", minimum=0, maximum=MAX_UNIT_CENTS
    )


def _check_line_amount(label: str, qty: int, unit_cents: int) -> None:
    if qty * unit_cents > MAX_LINE_CENTS:
        raise ValidationError(f"{label} amount {qty * unit_cents} cents is implausibly large")


def _supplier_parent(imp: _Importer, row: dict[str, Any], field: str = "supplier_code") -> Any:
    code = require_code(_text(row, field), field="supplier code")
    return _parent_row(imp.conn, "suppliers", "code", code, "supplier")


def _order_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_text(
        _text(row, "purchase_order_number"), field="purchase order number", max_length=64
    ).upper()
    return _parent_row(imp.conn, "purchase_orders", "number", number, "purchase order")


def import_suppliers(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "email", "payment_terms_days", "status", "note", "closed_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="supplier code")
        status = require_choice(
            _text(row, "status", default="active"), SUPPLIER_STATUSES, field="status"
        )
        closed_at = _opt_timestamp(row, "closed_at")
        if (status == "closed") != bool(closed_at):
            raise ValidationError(f"supplier {code} is {status} but its closed_at disagrees")
        values = (
            require_text(_text(row, "name"), field="supplier name"),
            optional_email(_text(row, "email")) or "",
            require_int_range(
                _int(row, "payment_terms_days", default=30),
                field="payment terms days",
                minimum=0,
                maximum=365,
            ),
            status,
            optional_text(_text(row, "note"), field="note"),
            closed_at,
        )
        existing_row = _existing_row(imp.conn, "suppliers", "code", code)
        _terminal_field_upsert(
            imp,
            "suppliers",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"supplier {code}",
            terminal_statuses=("closed",),
            key_field="code",
            insert_split=5,
        )

    imp._each("suppliers", rows, handle)


def import_purchase_orders(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "supplier_id",
        "status",
        "expected_at",
        "note",
        "approved_at",
        "cancelled_at",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_text(
            _text(row, "number"), field="purchase order number", max_length=64
        ).upper()
        supplier = _supplier_parent(imp, row)
        status = require_choice(_text(row, "status", default="draft"), PO_STATUSES, field="status")
        approved_at = _opt_timestamp(row, "approved_at")
        cancelled_at = _opt_timestamp(row, "cancelled_at")
        # A cancelled order may or may not have been approved first.
        if status in ("approved", "partially_received", "received") and not approved_at:
            raise ValidationError(f"purchase order {number} is {status} but has no approved_at")
        if status == "draft" and approved_at:
            raise ValidationError(f"purchase order {number} is draft but carries an approved_at")
        if (status == "cancelled") != bool(cancelled_at):
            raise ValidationError(
                f"purchase order {number} is {status} but its cancelled_at disagrees"
            )
        if status == "cancelled" and approved_at and cancelled_at < approved_at:
            raise ValidationError(f"purchase order {number} cancelled before it was approved")
        cancel_reason = optional_text(_text(row, "cancel_reason"), field="cancel reason")
        if cancel_reason and status != "cancelled":
            raise ValidationError(f"purchase order {number} is {status} but carries a reason")
        values = (
            int(supplier["id"]),
            status,
            _opt_date(row, "expected_at"),
            optional_text(_text(row, "note"), field="note"),
            approved_at,
            cancelled_at,
            cancel_reason,
        )
        existing_row = _existing_row(imp.conn, "purchase_orders", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if (
            existing is None
            and str(supplier["status"]) == "closed"
            and not imp.was_created("suppliers", str(supplier["code"]))
            and status in ("draft", "approved", "partially_received")
        ):
            raise StateError(f"supplier {supplier['code']} is closed; no new orders may name it")
        _terminal_field_upsert(
            imp,
            "purchase_orders",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"purchase order {number}",
            terminal_statuses=("cancelled",),
            key_field="number",
            insert_split=4,
        )

    imp._each("purchase_orders", rows, handle)


def import_purchase_order_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "item_code",
        "description",
        "qty_ordered",
        "unit_cents",
        "qty_received",
        "qty_rejected",
    )

    def handle(row: dict[str, Any]) -> None:
        order = _order_parent(imp, row)
        line_no = _qty(row, "line_no", maximum=1_000_000)
        qty_ordered = _qty(row, "qty_ordered")
        unit_cents = _unit_cents(row)
        _check_line_amount(f"order {order['number']} line {line_no}", qty_ordered, unit_cents)
        values = (
            require_code(_text(row, "item_code"), field="item code"),
            optional_text(_text(row, "description"), field="description"),
            qty_ordered,
            unit_cents,
            _qty(row, "qty_received", minimum=0, maximum=_MAX_CUMULATIVE_QTY),
            _qty(row, "qty_rejected", minimum=0, maximum=_MAX_CUMULATIVE_QTY),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM purchase_order_lines WHERE purchase_order_id = ? AND line_no = ?",
            (int(order["id"]), line_no),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_child(
            imp,
            parent_entity="purchase_orders",
            parent_key=str(order["number"]),
            parent_status=str(order["status"]),
            terminal_statuses=("approved", "partially_received", "received", "cancelled"),
            label=f"purchase order {order['number']} is {order['status']}; lines are frozen",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _field_upsert(
            imp,
            "purchase_order_lines",
            f"{order['number']}:{line_no}",
            existing,
            table="purchase_order_lines",
            fields=fields,
            values=values,
            insert_prefix=("purchase_order_id", "line_no"),
            insert_values=(int(order["id"]), line_no, *values),
        )

    imp._each("purchase_order_lines", rows, handle)


def _receipt_candidates(imp: _Importer, order_id: int) -> list[Any]:
    return imp.conn.execute(
        "SELECT * FROM purchase_receipts WHERE purchase_order_id = ? ORDER BY id",
        (order_id,),
    ).fetchall()


def _receipt_at(imp: _Importer, order: Any, row: dict[str, Any]) -> Any:
    index = _qty(row, "receipt_index", minimum=0, maximum=1_000_000)
    candidates = _receipt_candidates(imp, int(order["id"]))
    if index >= len(candidates):
        raise NotFoundError("purchase receipt", f"{order['number']}#{index}")
    return candidates[index]


def _guard_receipt_child(
    imp: _Importer,
    order: Any,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    """Receipts and their lines cannot land on a draft or cancelled order."""
    _guard_numbered_parent(
        imp,
        "purchase_orders",
        "purchase order",
        order,
        ("draft", "cancelled"),
        existing_row,
        fields,
        values,
    )


def import_purchase_receipts(imp: _Importer, rows: list[Any]) -> None:
    fields = ("received_at", "reference", "note", "actor")

    def handle(row: dict[str, Any]) -> None:
        order = _order_parent(imp, row)
        index = _qty(row, "receipt_index", minimum=0, maximum=1_000_000)
        values = (
            _required_timestamp(row, "received_at"),
            optional_text(_text(row, "reference"), field="reference", max_length=100),
            optional_text(_text(row, "note"), field="note"),
            optional_text(_text(row, "actor"), field="actor", max_length=200),
        )
        candidates = _receipt_candidates(imp, int(order["id"]))
        existing_row = candidates[index] if index < len(candidates) else None
        _guard_receipt_child(imp, order, existing_row, fields, values)
        _history_field_upsert(
            imp,
            "purchase_receipts",
            f"{order['number']}#{index}",
            existing_row,
            table="purchase_receipts",
            fields=fields,
            values=values,
            insert_prefix=("purchase_order_id",),
            insert_suffix=("created_at",),
            insert_values=(int(order["id"]), *values, _timestamp(row, "created_at")),
            label=f"receipt {order['number']}#{index}",
        )

    imp._each("purchase_receipts", rows, handle)


def import_purchase_receipt_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("qty_received", "qty_rejected")

    def handle(row: dict[str, Any]) -> None:
        order = _order_parent(imp, row)
        receipt = _receipt_at(imp, order, row)
        line_no = _qty(row, "purchase_order_line_no", maximum=1_000_000)
        line = imp.conn.execute(
            "SELECT * FROM purchase_order_lines WHERE purchase_order_id = ? AND line_no = ?",
            (int(order["id"]), line_no),
        ).fetchone()
        if line is None:
            raise NotFoundError("purchase order line", f"{order['number']}:{line_no}")
        values = (
            _qty(row, "qty_received", minimum=0),
            _qty(row, "qty_rejected", minimum=0),
        )
        if sum(values) == 0:
            raise ValidationError(
                f"receipt line {order['number']}:{line_no} received and rejected are both zero"
            )
        existing_row = imp.conn.execute(
            "SELECT * FROM purchase_receipt_lines "
            "WHERE receipt_id = ? AND purchase_order_line_id = ?",
            (int(receipt["id"]), int(line["id"])),
        ).fetchone()
        _guard_receipt_child(imp, order, existing_row, fields, values)
        _history_field_upsert(
            imp,
            "purchase_receipt_lines",
            f"{order['number']}#{receipt['id']}:{line_no}",
            existing_row,
            table="purchase_receipt_lines",
            fields=fields,
            values=values,
            insert_prefix=("receipt_id", "purchase_order_line_id"),
            insert_values=(int(receipt["id"]), int(line["id"]), *values),
            label=f"receipt line {order['number']}:{line_no}",
        )

    imp._each("purchase_receipt_lines", rows, handle)
