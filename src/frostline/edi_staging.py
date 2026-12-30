"""Staging inbound EDI 940 interchanges (split).

Split out of :mod:`frostline.edi` for size; re-exported there so
callers see one EDI module. Staging records exactly what the file
asked for, with a per-segment error report, before any staged order
is applied.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.edi_parse import parse_940
from frostline.edi_resolution import _resolution_errors
from frostline.edi_schema import require_edi_schema
from frostline.errors import ConflictError, ValidationError
from frostline.timeutil import now_ts

__all__ = ["stage_940"]

_audit = audit.entity_recorder("edi_interchange", "edi")


def stage_940(
    conn: sqlite3.Connection,
    text: str,
    *,
    source_name: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Stage one 940 file; duplicate sender/control is a conflict."""
    require_edi_schema(conn)
    if not isinstance(source_name, str):
        raise ValidationError(f"source name must be text, got {source_name!r}")
    parsed = parse_940(text)
    now = now_ts()
    with db.transaction(conn):
        duplicate = conn.execute(
            "SELECT id, status FROM edi_interchanges WHERE sender_id = ? AND control_number = ?",
            (parsed["sender_id"], parsed["control_number"]),
        ).fetchone()
        if duplicate is not None:
            raise ConflictError(
                f"EDI interchange {parsed['control_number']} from {parsed['sender_id']} "
                f"was already staged as interchange {duplicate['id']} ({duplicate['status']})"
            )
        seen_refs: set[str] = set()
        for transaction in parsed["transactions"]:
            transaction["errors"].extend(_resolution_errors(conn, transaction["order"], seen_refs))
        envelope_errors: list[dict[str, Any]] = parsed["envelope_errors"]
        total_errors = len(envelope_errors) + sum(len(t["errors"]) for t in parsed["transactions"])
        status = "rejected" if envelope_errors else "staged"
        cursor = conn.execute(
            "INSERT INTO edi_interchanges (sender_id, receiver_id, control_number, "
            "interchange_at, source_name, status, transaction_count, segment_count, "
            "error_count, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                parsed["sender_id"],
                parsed["receiver_id"],
                parsed["control_number"],
                parsed["interchange_at"],
                source_name[:200],
                status,
                len(parsed["transactions"]),
                parsed["segment_count"],
                total_errors,
                now,
            ),
        )
        interchange_id = int(cursor.lastrowid or 0)
        staged: list[dict[str, Any]] = []
        for error in envelope_errors:
            _insert_error(conn, interchange_id, None, error, now)
        for transaction in parsed["transactions"]:
            spec = transaction["order"]
            order_status = "error" if transaction["errors"] else "staged"
            cursor = conn.execute(
                "INSERT INTO edi_staged_orders (interchange_id, transaction_control, "
                "order_reference, customer_code, requested_ship_at, carrier, note, "
                "status, error_count, staged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    interchange_id,
                    spec["transaction_control"],
                    spec["reference"],
                    spec["customer_code"],
                    spec["requested_ship_at"],
                    spec["carrier"],
                    spec["note"],
                    order_status,
                    len(transaction["errors"]),
                    now,
                ),
            )
            staged_id = int(cursor.lastrowid or 0)
            for line in spec["lines"]:
                conn.execute(
                    "INSERT INTO edi_staged_lines (staged_order_id, line_number, sku, "
                    "qty_units, uom) VALUES (?, ?, ?, ?, ?)",
                    (staged_id, line["line_number"], line["sku"], line["qty_units"], line["uom"]),
                )
            for error in transaction["errors"]:
                _insert_error(conn, interchange_id, staged_id, error, now)
            staged.append(
                {
                    "staged_order_id": staged_id,
                    "reference": spec["reference"],
                    "customer_code": spec["customer_code"],
                    "status": order_status,
                    "lines": len(spec["lines"]),
                    "errors": transaction["errors"],
                }
            )
        _audit(
            conn,
            actor,
            "stage",
            interchange_id,
            {
                "sender": parsed["sender_id"],
                "control_number": parsed["control_number"],
                "status": status,
                "orders": [entry["reference"] for entry in staged],
                "errors": total_errors,
            },
        )
    return {
        "interchange_id": interchange_id,
        "sender_id": parsed["sender_id"],
        "receiver_id": parsed["receiver_id"],
        "control_number": parsed["control_number"],
        "status": status,
        "transaction_count": len(parsed["transactions"]),
        "segment_count": parsed["segment_count"],
        "error_count": total_errors,
        "orders": staged,
        "envelope_errors": envelope_errors,
    }


def _insert_error(
    conn: sqlite3.Connection,
    interchange_id: int,
    staged_order_id: int | None,
    error: dict[str, Any],
    now: str,
) -> None:
    conn.execute(
        "INSERT INTO edi_segment_errors (interchange_id, staged_order_id, "
        "segment_index, segment_tag, segment_text, message, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            interchange_id,
            staged_order_id,
            error["segment_index"],
            error["segment_tag"],
            error["segment"][:500],
            error["message"],
            now,
        ),
    )
