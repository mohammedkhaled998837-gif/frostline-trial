"""Receipt booking and lifecycle transitions.

Covers booking an expected delivery, amending its lines before
unloading, dock arrival, starting to receive, completing (including
short-close with a note), and cancelling before any units land. The
unloading itself is in :mod:`frostline.receiving_putaway`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError
from frostline.receiving_core import (
    ReceiptLineInput,
    customer_row,
    get_receipt,
    insert_line,
    line_row,
    line_summary,
    receipt_row,
    require_status,
)
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import optional_text, require_code

_audit = audit.entity_recorder("receipt", "receipt")


def create_receipt(
    conn: sqlite3.Connection,
    *,
    reference: str,
    customer_code: str,
    expected_at: str | None = None,
    dock_door: str = "",
    carrier: str = "",
    note: str = "",
    lines: tuple[ReceiptLineInput, ...] = (),
    allow_expired: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Book an expected delivery for an active customer.

    Lines may be supplied up front or added later with :func:`add_line`
    while the receipt is still ``expected`` or ``arrived``. A line whose
    expiry date is already past is rejected unless ``allow_expired``
    is set, so expired goods are never booked by accident. Suspended
    or closed customers cannot book new receipts.
    """
    normalized_ref = require_code(reference, field="reference")
    customer = customer_row(conn, customer_code)
    if customer["status"] != "active":
        raise StateError(
            f"customer {customer['code']} is {customer['status']} and cannot book new receipts"
        )
    expected = normalize_ts(expected_at, field="expected_at") if expected_at else ""
    with db_module.transaction(conn):
        clash = conn.execute(
            "SELECT id FROM receipts WHERE reference = ?", (normalized_ref,)
        ).fetchone()
        if clash is not None:
            raise ConflictError(f"receipt reference {normalized_ref} already exists")
        conn.execute(
            "INSERT INTO receipts (customer_id, reference, status, expected_at, "
            "dock_door, carrier, note, created_at) VALUES (?, ?, 'expected', ?, ?, ?, ?, ?)",
            (
                int(customer["id"]),
                normalized_ref,
                expected,
                optional_text(dock_door, field="dock_door", max_length=40),
                optional_text(carrier, field="carrier", max_length=120),
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        row = receipt_row(conn, normalized_ref)
        for line in lines:
            insert_line(conn, row, customer, line, allow_expired=allow_expired)
        _audit(
            conn,
            actor,
            "create",
            normalized_ref,
            {"customer": customer["code"], "lines": len(lines)},
        )
    return get_receipt(conn, reference=normalized_ref)


def add_line(
    conn: sqlite3.Connection,
    *,
    reference: str,
    line: ReceiptLineInput,
    allow_expired: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add an expected line before receiving starts."""
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        if receipt["status"] not in ("expected", "arrived"):
            raise StateError(
                f"receipt {receipt['reference']} is {receipt['status']}; "
                "lines can only be added while expected or arrived"
            )
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = ?", (int(receipt["customer_id"]),)
        ).fetchone()
        line_id = insert_line(conn, receipt, customer, line, allow_expired=allow_expired)
        _audit(
            conn,
            actor,
            "add_line",
            receipt["reference"],
            {"line_id": line_id, "sku": line.sku.upper(), "lot_code": line.lot_code.upper()},
        )
        return line_summary(line_row(conn, int(receipt["id"]), line_id))


def arrive_receipt(
    conn: sqlite3.Connection,
    *,
    reference: str,
    at: str | None = None,
    dock_door: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Mark an expected truck as arrived at a dock door."""
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        require_status(receipt, ("expected",), "arrive")
        arrived_at = normalize_ts(at, field="arrived_at") if at else now_ts()
        door = (
            optional_text(dock_door, field="dock_door", max_length=40)
            if dock_door is not None
            else str(receipt["dock_door"])
        )
        conn.execute(
            "UPDATE receipts SET status = 'arrived', arrived_at = ?, dock_door = ? WHERE id = ?",
            (arrived_at, door, int(receipt["id"])),
        )
        _audit(
            conn,
            actor,
            "arrive",
            receipt["reference"],
            {"arrived_at": arrived_at, "dock_door": door},
        )
    return get_receipt(conn, reference=reference)


def start_receiving(
    conn: sqlite3.Connection, *, reference: str, actor: str | None = None
) -> dict[str, Any]:
    """Open an arrived receipt for unloading."""
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        require_status(receipt, ("arrived",), "start receiving")
        conn.execute("UPDATE receipts SET status = 'receiving' WHERE id = ?", (int(receipt["id"]),))
        _audit(conn, actor, "start", receipt["reference"])
    return get_receipt(conn, reference=reference)


# Completion and cancellation live in ``receiving_booking_closing``
# (split for size); re-exported here so callers see one booking module.
from frostline.receiving_booking_closing import _append_note as _append_note  # noqa: E402, PLC0414
from frostline.receiving_booking_closing import cancel_receipt as cancel_receipt  # noqa: E402, PLC0414
from frostline.receiving_booking_closing import (  # noqa: E402
    complete_receipt as complete_receipt,  # noqa: PLC0414
)
