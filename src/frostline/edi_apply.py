"""Apply staged EDI 940 interchanges to draft orders (split)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db, orders
from frostline.edi import _audit, _insert_error
from frostline.edi_schema import require_edi_schema
from frostline.errors import ConflictError, FrostlineError, NotFoundError, StateError
from frostline.timeutil import now_ts
from frostline.validation import require_positive_int


def apply_interchange(
    conn: sqlite3.Connection, interchange_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Create draft orders for the clean staged orders in a file.

    Per-order atomicity: one order failing at apply time (the catalog
    moved since staging) is recorded against that staged order and
    the rest still apply. Re-applying is safe: applied orders are
    skipped, and an order that already exists for the same customer
    (a crash between create and mark) is adopted as applied.
    """
    require_edi_schema(conn)
    interchange_id = require_positive_int(interchange_id, field="interchange id")
    interchange = conn.execute(
        "SELECT * FROM edi_interchanges WHERE id = ?", (interchange_id,)
    ).fetchone()
    if interchange is None:
        raise NotFoundError("edi interchange", interchange_id)
    if str(interchange["status"]) == "rejected":
        raise StateError(
            f"EDI interchange {interchange_id} was rejected at staging "
            "(envelope errors); fix the file and re-send it under a new control number"
        )
    staged = list(
        conn.execute(
            "SELECT * FROM edi_staged_orders WHERE interchange_id = ? ORDER BY id",
            (interchange_id,),
        )
    )
    applied: list[str] = []
    errors: list[dict[str, str]] = []
    skipped = 0
    for row in staged:
        if str(row["status"]) == "applied":
            applied.append(str(row["created_order_reference"]))
            continue
        if str(row["status"]) == "error" and _has_staging_errors(conn, int(row["id"])):
            skipped += 1
            continue
        lines = [
            (str(line["sku"]), int(line["qty_units"]))
            for line in conn.execute(
                "SELECT sku, qty_units FROM edi_staged_lines "
                "WHERE staged_order_id = ? ORDER BY line_number, id",
                (row["id"],),
            )
        ]
        try:
            order = orders.create_order(
                conn,
                customer_code=str(row["customer_code"]),
                reference=str(row["order_reference"]),
                requested_ship_at=str(row["requested_ship_at"]) or None,
                carrier=str(row["carrier"]) or None,
                note=str(row["note"]) or None,
                lines=lines,
                actor=actor,
            )
            created_reference = str(order["reference"])
        except ConflictError:
            existing = conn.execute(
                "SELECT o.reference, c.code AS customer_code FROM orders o "
                "JOIN customers c ON c.id = o.customer_id "
                "WHERE UPPER(o.reference) = ?",
                (str(row["order_reference"]).upper(),),
            ).fetchone()
            if (
                existing is None
                or str(existing["customer_code"]).upper() != str(row["customer_code"]).upper()
            ):
                errors.append(
                    {
                        "reference": str(row["order_reference"]),
                        "error": f"order reference {row['order_reference']} already exists",
                    }
                )
                _mark_apply_error(conn, interchange_id, row, errors[-1]["error"])
                continue
            created_reference = str(existing["reference"])
        except FrostlineError as exc:
            errors.append({"reference": str(row["order_reference"]), "error": str(exc)})
            _mark_apply_error(conn, interchange_id, row, str(exc))
            continue
        with db.transaction(conn):
            conn.execute(
                "UPDATE edi_staged_orders SET status = 'applied', "
                "created_order_reference = ?, applied_at = ? WHERE id = ?",
                (created_reference, now_ts(), row["id"]),
            )
        applied.append(created_reference)
    remaining = conn.execute(
        "SELECT COUNT(*) AS n FROM edi_staged_orders "
        "WHERE interchange_id = ? AND status <> 'applied'",
        (interchange_id,),
    ).fetchone()
    if applied and int(remaining["n"]) == 0:
        status = "applied"
    elif applied:
        status = "partial"
    else:
        status = str(interchange["status"])
    with db.transaction(conn):
        conn.execute(
            "UPDATE edi_interchanges SET status = ?, "
            "applied_at = CASE WHEN ? > 0 THEN ? ELSE applied_at END, "
            "error_count = (SELECT COUNT(*) FROM edi_segment_errors "
            "WHERE interchange_id = ?) WHERE id = ?",
            (status, len(applied), now_ts(), interchange_id, interchange_id),
        )
        _audit(
            conn,
            actor,
            "apply",
            interchange_id,
            {"status": status, "applied": applied, "errors": errors},
        )
    return {
        "interchange_id": interchange_id,
        "status": status,
        "applied": applied,
        "skipped_error_orders": skipped,
        "errors": errors,
    }


def _has_staging_errors(conn: sqlite3.Connection, staged_order_id: int) -> bool:
    """True when an error order failed at staging, not only at apply.

    Apply failures (the catalog moved after staging) stay retryable:
    fix the catalog and apply again. Staging errors are in the file
    itself, so the order can never apply as staged.
    """
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM edi_segment_errors "
        "WHERE staged_order_id = ? AND message NOT LIKE 'apply failed:%'",
        (staged_order_id,),
    ).fetchone()
    return int(row["n"]) > 0


def _mark_apply_error(
    conn: sqlite3.Connection,
    interchange_id: int,
    row: sqlite3.Row,
    message: str,
) -> None:
    now = now_ts()
    with db.transaction(conn):
        conn.execute(
            "UPDATE edi_staged_orders SET status = 'error', "
            "error_count = error_count + 1 WHERE id = ?",
            (row["id"],),
        )
        _insert_error(
            conn,
            interchange_id,
            int(row["id"]),
            {
                "segment_index": 0,
                "segment_tag": "",
                "segment": "",
                "message": f"apply failed: {message}",
            },
            now,
        )
