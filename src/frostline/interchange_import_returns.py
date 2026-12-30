"""Returns handlers for snapshot import (format version 4).

Authorizations are keyed by RMA number, lines by RMA plus product.
A closed or cancelled RMA is terminal: an identical re-import
converges, any rewrite is refused, and new or changed lines cannot
be added under a pre-existing terminal RMA (restoring finished
history into a fresh database still works, because the RMA arrives
in the same document). Orders are not snapshot entities, so the
order reference links only when that order already exists for the
same customer; the credit note number rides as data, exactly as the
returns service records it once billing has issued it. Line counters
mirror the schema CHECKs, so an imported line can never disposition
more units than it received.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _guard_closed_customer,
    _int,
    _opt_timestamp,
    _optional_code,
    _text,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.returns import RETURN_STATUSES, TERMINAL_STATUSES
from frostline.timeutil import normalize_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _required_ts(row: dict[str, Any], field: str) -> str:
    raw = _text(row, field)
    if not raw:
        raise ValidationError(f"{field} must be a timestamp, got {raw!r}")
    return normalize_ts(raw, field=field)


def _check_status_stamps(
    number: str,
    status: str,
    *,
    received_at: str,
    inspected_at: str,
    closed_at: str,
    cancelled_at: str,
) -> None:
    """Status and lifecycle stamps must tell the same story."""
    if status == "closed" and not closed_at:
        raise ValidationError(f"return {number} is closed but has no closed_at")
    if status == "cancelled" and not cancelled_at:
        raise ValidationError(f"return {number} is cancelled but has no cancelled_at")
    if status != "closed" and closed_at:
        raise ValidationError(f"return {number} is {status} but carries a closed_at")
    if status != "cancelled" and cancelled_at:
        raise ValidationError(f"return {number} is {status} but carries a cancelled_at")
    if status == "authorized" and (received_at or inspected_at):
        raise ValidationError(
            f"return {number} is authorized but carries received/inspected stamps"
        )
    if status in ("received", "inspected", "closed") and not received_at:
        raise ValidationError(f"return {number} is {status} but has no received_at")
    if status == "inspected" and not inspected_at:
        raise ValidationError(f"return {number} is inspected but has no inspected_at")
    if status == "cancelled" and received_at:
        raise ValidationError(
            f"return {number} is cancelled but carries a received_at; "
            "a return with received units is closed, not cancelled"
        )


def import_return_authorizations(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "customer_id",
        "order_id",
        "status",
        "reason",
        "restock_fee_bp",
        "suggested_credit_cents",
        "credit_note_number",
        "note",
        "authorized_at",
        "received_at",
        "inspected_at",
        "closed_at",
        "cancelled_at",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="return number")
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer = imp.conn.execute(
            "SELECT * FROM customers WHERE code = ?", (customer_code,)
        ).fetchone()
        if customer is None:
            raise NotFoundError("customer", customer_code)
        order_reference = _optional_code(row, "order_reference")
        order_id: int | None = None
        if order_reference:
            order = imp.conn.execute(
                "SELECT * FROM orders WHERE reference = ?", (order_reference,)
            ).fetchone()
            if order is None:
                raise NotFoundError("order", order_reference)
            if int(order["customer_id"]) != int(customer["id"]):
                raise ValidationError(
                    f"return {number}: order {order_reference} belongs to "
                    f"another customer, not {customer_code}"
                )
            order_id = int(order["id"])
        status = require_choice(
            _text(row, "status", default="authorized"), RETURN_STATUSES, field="status"
        )
        received_at = _opt_timestamp(row, "received_at")
        inspected_at = _opt_timestamp(row, "inspected_at")
        closed_at = _opt_timestamp(row, "closed_at")
        cancelled_at = _opt_timestamp(row, "cancelled_at")
        _check_status_stamps(
            number,
            status,
            received_at=received_at,
            inspected_at=inspected_at,
            closed_at=closed_at,
            cancelled_at=cancelled_at,
        )
        values = (
            int(customer["id"]),
            order_id,
            status,
            require_text(_text(row, "reason"), field="reason", max_length=500),
            require_int_range(
                _int(row, "restock_fee_bp"), field="restock_fee_bp", minimum=0, maximum=10000
            ),
            require_non_negative_int(
                _int(row, "suggested_credit_cents"), field="suggested_credit_cents"
            ),
            _optional_code(row, "credit_note_number"),
            optional_text(_text(row, "note"), field="note", max_length=500),
            _required_ts(row, "authorized_at"),
            received_at,
            inspected_at,
            closed_at,
            cancelled_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM return_authorizations WHERE number = ?", (number,)
        ).fetchone()
        _guard_closed_customer(
            imp,
            customer=customer,
            customer_code=customer_code,
            existing_row=existing_row,
            fields=fields,
            values=values,
            message=(
                f"customer {customer_code} is closed; returns cannot "
                "be authorized for a closed customer"
            ),
        )
        numbered_upsert(
            imp,
            "return_authorizations",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"return {number}",
            terminal_statuses=TERMINAL_STATUSES,
            guard_stamps=False,
        )

    imp._each("return_authorizations", rows, handle)


# Return lines live in returns_snapshot_lines; re-exported here so
# handler discovery and existing imports see one returns import module.
from frostline.returns_snapshot_lines import (  # noqa: E402
    _lot_id,  # noqa: F401
    import_return_lines,  # noqa: F401
)
