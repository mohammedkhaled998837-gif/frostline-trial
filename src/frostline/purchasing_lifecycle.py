"""Purchase-order approval and cancellation.

Split from :mod:`frostline.purchasing` at the lifecycle seam; the
public names are re-exported there so callers keep one import.
Approval freezes the lines for receiving; cancellation is only for
orders nothing has arrived against and no live invoice bills. A
supplier fenced by a quality hold after drafting cannot be
approved until the hold is released.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import StateError
from frostline.purchasing_orders import _po_lines, _po_row, get_purchase_order
from frostline.purchasing_schema import require_purchasing_schema
from frostline.supplierhold import refuse_if_on_quality_hold
from frostline.timeutil import now_ts
from frostline.validation import optional_text

__all__ = [
    "approve_purchase_order",
    "cancel_purchase_order",
]

_audit = audit.entity_recorder("purchase_order", "purchasing.order")


def approve_purchase_order(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Approve a draft order with at least one line for receiving."""
    require_purchasing_schema(conn)
    with transaction(conn):
        row = _po_row(conn, number)
        if row["status"] != "draft":
            raise StateError(f"purchase order {row['number']} is {row['status']}; cannot approve")
        if not _po_lines(conn, int(row["id"])):
            raise StateError(
                f"purchase order {row['number']} has no lines; add one before approving"
            )
        refuse_if_on_quality_hold(conn, str(row["supplier_code"]))
        conn.execute(
            "UPDATE purchase_orders SET status = 'approved', approved_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit(conn, actor, "approve", row["number"])
    return get_purchase_order(conn, number)


def cancel_purchase_order(
    conn: sqlite3.Connection, number: str, *, reason: str = "", actor: str | None = None
) -> dict[str, Any]:
    """Cancel an order nothing has been received against."""
    require_purchasing_schema(conn)
    cleaned_reason = optional_text(reason, field="cancel reason")
    with transaction(conn):
        row = _po_row(conn, number)
        if row["status"] not in ("draft", "approved"):
            raise StateError(
                f"purchase order {row['number']} is {row['status']}; only draft or "
                "approved orders with nothing received can be cancelled"
            )
        live_invoice = conn.execute(
            "SELECT invoice_number FROM supplier_invoices "
            "WHERE purchase_order_id = ? AND voided_at = '' LIMIT 1",
            (int(row["id"]),),
        ).fetchone()
        if live_invoice is not None:
            raise StateError(
                f"purchase order {row['number']} has live supplier invoice "
                f"{live_invoice['invoice_number']}; void it before cancelling"
            )
        conn.execute(
            "UPDATE purchase_orders SET status = 'cancelled', cancelled_at = ?, "
            "cancel_reason = ? WHERE id = ?",
            (now_ts(), cleaned_reason, int(row["id"])),
        )
        _audit(conn, actor, "cancel", row["number"], {"reason": cleaned_reason})
    return get_purchase_order(conn, number)
