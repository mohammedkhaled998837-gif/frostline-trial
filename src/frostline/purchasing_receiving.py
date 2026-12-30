"""Receiving deliveries against purchase orders.

Split from :mod:`frostline.purchasing` at the receiving seam; the
public name is re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.purchasing import MAX_LINES, MAX_QTY, _po_lines, _po_row, get_purchase_order
from frostline.purchasing_schema import require_purchasing_schema
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import optional_text, require_non_negative_int, require_positive_int

_audit = audit.entity_recorder("purchase_order", "purchasing.order")


def receive_purchase_order(
    conn: sqlite3.Connection,
    number: str,
    *,
    lines: Sequence[Mapping[str, Any]],
    at: str | None = None,
    reference: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record a delivery against an approved order.

    Each entry names a ``line_no`` with ``qty_received`` and/or
    ``qty_rejected``. Over-receipt is recorded as variance; rejected
    units never satisfy the order. The order becomes ``received``
    once every line is covered, else ``partially_received``.
    """
    require_purchasing_schema(conn)
    if lines is None or isinstance(lines, (str, bytes, Mapping)) or not lines:
        raise ValidationError("receiving needs at least one line")
    if len(lines) > MAX_LINES:
        raise ValidationError(f"too many receipt lines (limit {MAX_LINES})")
    if at is not None and not isinstance(at, str):
        raise ValidationError("received_at must be an ISO timestamp")
    received_at = require_not_future(at, field="received_at") if at is not None else now_ts()
    cleaned_reference = optional_text(reference, field="reference", max_length=100)
    cleaned_note = optional_text(note, field="note")
    entries: list[tuple[int, int, int]] = []
    seen: set[int] = set()
    for raw in lines:
        if not isinstance(raw, Mapping):
            raise ValidationError(f"receipt line must be a mapping, got {raw!r}")
        line_no = require_positive_int(raw.get("line_no", 0), field="line_no")
        if line_no in seen:
            raise ValidationError(f"line {line_no} appears twice in this receipt")
        seen.add(line_no)
        got = require_non_negative_int(raw.get("qty_received", 0), field="qty_received")
        rejected = require_non_negative_int(raw.get("qty_rejected", 0), field="qty_rejected")
        if got + rejected == 0:
            raise ValidationError(f"line {line_no}: received and rejected are both zero")
        if got > MAX_QTY or rejected > MAX_QTY:
            raise ValidationError(f"line {line_no}: quantity is implausibly large")
        entries.append((line_no, got, rejected))
    with transaction(conn):
        row = _po_row(conn, number)
        if row["status"] not in ("approved", "partially_received"):
            raise StateError(
                f"purchase order {row['number']} is {row['status']}; only approved "
                "orders can be received against"
            )
        by_no = {int(line["line_no"]): line for line in _po_lines(conn, int(row["id"]))}
        for line_no, _got, _rejected in entries:
            if line_no not in by_no:
                raise NotFoundError("purchase order line", f"{row['number']}:{line_no}")
        cursor = conn.execute(
            "INSERT INTO purchase_receipts (purchase_order_id, received_at, reference, "
            "note, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (int(row["id"]), received_at, cleaned_reference, cleaned_note, actor or "", now_ts()),
        )
        receipt_id = int(cursor.lastrowid or 0)
        for line_no, got, rejected in entries:
            line = by_no[line_no]
            conn.execute(
                "INSERT INTO purchase_receipt_lines (receipt_id, purchase_order_line_id, "
                "qty_received, qty_rejected) VALUES (?, ?, ?, ?)",
                (receipt_id, int(line["id"]), got, rejected),
            )
            conn.execute(
                "UPDATE purchase_order_lines SET qty_received = qty_received + ?, "
                "qty_rejected = qty_rejected + ? WHERE id = ?",
                (got, rejected, int(line["id"])),
            )
        refreshed = _po_lines(conn, int(row["id"]))
        complete = all(int(line["qty_received"]) >= int(line["qty_ordered"]) for line in refreshed)
        status = "received" if complete else "partially_received"
        conn.execute("UPDATE purchase_orders SET status = ? WHERE id = ?", (status, int(row["id"])))
        _audit(
            conn,
            actor,
            "receive",
            row["number"],
            {
                "receipt_id": receipt_id,
                "reference": cleaned_reference,
                "status": status,
                "lines": [
                    {"line_no": n, "qty_received": g, "qty_rejected": r} for n, g, r in entries
                ],
            },
        )
    result = get_purchase_order(conn, number)
    result["receipt_id"] = receipt_id
    return result
