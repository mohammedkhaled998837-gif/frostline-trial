"""Shared recall helpers: boundary checks, row lookup, presentation.

Split out of :mod:`frostline.recall` for size; the recall lifecycle
modules (opening, actions, recovery, reports) all read recalls
through these helpers so the snapshot shape stays identical
everywhere it is shown.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.validation import require_code


def require_str(value: object, *, field: str) -> str:
    """Reject non-text input at the boundary with a typed error."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    return value


def _recall_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(require_str(number, field="recall number"), field="recall number")
    row: sqlite3.Row | None = conn.execute(
        "SELECT r.*, c.code AS customer_code, p.sku AS sku, "
        "p.name AS product_name FROM recalls r "
        "JOIN products p ON p.id = r.product_id "
        "JOIN customers c ON c.id = p.customer_id WHERE r.number = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("recall", normalized)
    return row


def _lot_rows(conn: sqlite3.Connection, recall_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT rl.*, l.status AS current_lot_status, "
            "l.expiry_date AS expiry_date, l.received_at AS received_at "
            "FROM recall_lots rl JOIN lots l ON l.id = rl.lot_id "
            "WHERE rl.recall_id = ? ORDER BY rl.lot_code, rl.id",
            (recall_id,),
        )
    )


def _exposure_rows(conn: sqlite3.Connection, recall_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT e.*, c.code AS customer_code, c.email AS customer_email, "
            "c.phone AS customer_phone, l.lot_code AS lot_code "
            "FROM recall_exposures e JOIN customers c ON c.id = e.customer_id "
            "JOIN lots l ON l.id = e.lot_id WHERE e.recall_id = ? "
            "ORDER BY c.code, e.order_reference, l.lot_code",
            (recall_id,),
        )
    )


def exposure_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    accounted = (
        int(row["returned_units"]) + int(row["destroyed_units"]) + int(row["written_off_units"])
    )
    result["accounted_units"] = accounted
    result["outstanding_units"] = int(row["shipped_units"]) - accounted
    return result


def _recall_dict(conn: sqlite3.Connection, recall: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(recall)
    lots = [row_to_dict(row) for row in _lot_rows(conn, int(recall["id"]))]
    exposures = [exposure_dict(row) for row in _exposure_rows(conn, int(recall["id"]))]
    result["lots"] = lots
    result["exposures"] = exposures
    result["affected_lot_count"] = len(lots)
    result["on_hand_units_at_open"] = sum(int(lot["on_hand_units_at_open"]) for lot in lots)
    result["shipped_units"] = sum(int(item["shipped_units"]) for item in exposures)
    result["accounted_units"] = sum(int(item["accounted_units"]) for item in exposures)
    result["outstanding_units"] = sum(int(item["outstanding_units"]) for item in exposures)
    result["blocked_lot_count"] = sum(1 for lot in lots if lot["containment"] == "blocked")
    return result


def _require_status(recall: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    if str(recall["status"]) not in allowed:
        raise StateError(
            f"recall {recall['number']} is {recall['status']}; cannot {action} "
            f"(allowed from: {', '.join(allowed)})"
        )
