"""Recall recovery accounting, closure, and cancellation.

Recovery records how shipped units of one exposure were accounted
for (returned against an RMA, destroyed at the customer, or written
off with a reason). Closure and cancellation live in
:mod:`frostline.recall_recovery_closure` and are re-exported here.
Opening, containment, and notification live in
:mod:`frostline.recall`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import NotFoundError, ValidationError
from frostline.inventory_common import customer_row
from frostline.recall import RECOVERY_KINDS, audit_recall
from frostline.recall_common import (
    _recall_dict,
    _recall_row,
    _require_status,
    require_str,
)
from frostline.recall_recovery_closure import cancel_recall, close_recall
from frostline.recall_schema import require_recall_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
)

__all__ = ["cancel_recall", "close_recall", "record_recovery"]


def _verify_rma(conn: sqlite3.Connection, reference: str, customer_id: int, qty: int) -> None:
    """A returned-units link must name a real RMA of the same customer."""
    present = conn.execute(
        "SELECT COUNT(*) AS n FROM sqlite_master WHERE type = 'table' "
        "AND name = 'return_authorizations'"
    ).fetchone()
    if present is None or int(present["n"]) == 0:
        return
    row = conn.execute(
        "SELECT customer_id, status FROM return_authorizations WHERE number = ?",
        (reference,),
    ).fetchone()
    if row is None:
        raise ValidationError(
            f"return authorization {reference} does not exist; "
            "authorize the return before recording recovered units against it"
        )
    if int(row["customer_id"]) != customer_id:
        raise ValidationError(f"return authorization {reference} belongs to a different customer")
    if str(row["status"]) == "cancelled":
        raise ValidationError(f"return authorization {reference} is cancelled")
    # The same physical returns cannot be counted under two recalls:
    # when the RMA carries lines, cumulative returned recoveries
    # citing it may not pass the quantity it expected.
    lines = conn.execute(
        "SELECT COALESCE(SUM(expected_qty), 0) AS expected, COUNT(*) AS n "
        "FROM return_lines WHERE return_id = ("
        "SELECT id FROM return_authorizations WHERE number = ?)",
        (reference,),
    ).fetchone()
    if lines is not None and int(lines["n"]) > 0:
        already = conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) AS qty FROM recall_recoveries "
            "WHERE kind = 'returned' AND reference = ?",
            (reference,),
        ).fetchone()
        counted = int(already["qty"]) if already is not None else 0
        if counted + qty > int(lines["expected"]):
            raise ValidationError(
                f"return authorization {reference} expected "
                f"{lines['expected']} units and {counted} are already "
                f"counted as returned; recording {qty} more would "
                "count the same units twice"
            )


def record_recovery(
    conn: sqlite3.Connection,
    number: str,
    *,
    customer_code: str,
    order_reference: str,
    lot_code: str,
    kind: str,
    qty: int,
    reference: str = "",
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Account for shipped units of one exposure as recovered."""
    require_recall_schema(conn)
    clean_kind = require_choice(
        require_str(kind, field="recovery kind"), RECOVERY_KINDS, field="recovery kind"
    )
    clean_qty = require_positive_int(qty, field="qty")
    clean_reference_text = require_str(reference, field="reference")
    clean_reference = (
        require_code(clean_reference_text, field="reference")
        if clean_reference_text.strip()
        else ""
    )
    clean_reason = optional_text(require_str(reason, field="reason"), field="reason")
    if clean_kind == "returned" and not clean_reference:
        raise ValidationError("returned units need the RMA number as --reference")
    if clean_kind in ("destroyed", "written_off") and not clean_reason:
        raise ValidationError(f"{clean_kind} units need a --reason")
    customer = customer_row(conn, require_str(customer_code, field="customer code"))
    clean_order = require_code(
        require_str(order_reference, field="order reference"), field="order reference"
    )
    clean_lot = require_code(require_str(lot_code, field="lot code"), field="lot code")
    counter = {
        "returned": "returned_units",
        "destroyed": "destroyed_units",
        "written_off": "written_off_units",
    }[clean_kind]
    with db_module.transaction(conn):
        recall = _recall_row(conn, number)
        _require_status(recall, ("open", "contained"), "record recovery")
        exposure = conn.execute(
            "SELECT e.* FROM recall_exposures e JOIN lots l ON l.id = e.lot_id "
            "WHERE e.recall_id = ? AND e.customer_id = ? "
            "AND e.order_reference = ? AND l.lot_code = ?",
            (recall["id"], customer["id"], clean_order, clean_lot),
        ).fetchone()
        if exposure is None:
            raise NotFoundError(
                "recall exposure",
                f"{recall['number']} {customer['code']} {clean_order} lot {clean_lot}",
            )
        outstanding = int(exposure["shipped_units"]) - (
            int(exposure["returned_units"])
            + int(exposure["destroyed_units"])
            + int(exposure["written_off_units"])
        )
        if clean_qty > outstanding:
            raise ValidationError(
                f"cannot record {clean_qty} {clean_kind} units; only "
                f"{outstanding} of {exposure['shipped_units']} shipped units "
                f"are still outstanding for {clean_order} lot {clean_lot}"
            )
        if clean_kind == "returned":
            _verify_rma(conn, clean_reference, int(customer["id"]), clean_qty)
        conn.execute(
            f"UPDATE recall_exposures SET {counter} = {counter} + ? WHERE id = ?",  # noqa: S608
            (clean_qty, exposure["id"]),
        )
        conn.execute(
            "INSERT INTO recall_recoveries (recall_id, exposure_id, kind, "
            "qty_units, reference, reason, recorded_by, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                recall["id"],
                exposure["id"],
                clean_kind,
                clean_qty,
                clean_reference,
                clean_reason,
                actor_name(actor),
                now_ts(),
            ),
        )
        audit_recall(
            conn,
            actor,
            "recovery",
            recall["number"],
            {
                "customer_code": str(customer["code"]),
                "order_reference": clean_order,
                "lot_code": clean_lot,
                "kind": clean_kind,
                "qty_units": clean_qty,
                "reference": clean_reference,
            },
        )
        return _recall_dict(conn, _recall_row(conn, str(recall["number"])))
