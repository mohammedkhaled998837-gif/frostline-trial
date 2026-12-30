"""Recall listing, containment, and notification (split)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import StateError
from frostline.inventory_common import customer_row
from frostline.inventory_lots import set_lot_status
from frostline.recall import (
    RECALL_STATUSES,
    _lot_rows,
    _recall_dict,
    _recall_row,
    _require_status,
    audit_recall,
    require_str,
)
from frostline.recall_schema import require_recall_schema
from frostline.timeutil import now_ts
from frostline.validation import capped_limit, require_choice, where_clause


def list_recalls(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    customer_code: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_recall_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("r.status = ?")
        params.append(
            require_choice(require_str(status, field="status"), RECALL_STATUSES, field="status")
        )
    if customer_code is not None:
        clauses.append("p.customer_id = ?")
        params.append(customer_row(conn, require_str(customer_code, field="customer code"))["id"])
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT r.number FROM recalls r JOIN products p ON p.id = r.product_id "  # noqa: S608
        f"{where} ORDER BY r.opened_at DESC, r.id DESC LIMIT ?",
        [*params, limit],
    ).fetchall()
    summaries = []
    for row in rows:
        full = _recall_dict(conn, _recall_row(conn, str(row["number"])))
        summaries.append(
            {
                key: full[key]
                for key in (
                    "number",
                    "customer_code",
                    "sku",
                    "status",
                    "severity",
                    "reason",
                    "opened_at",
                    "affected_lot_count",
                    "on_hand_units_at_open",
                    "shipped_units",
                    "outstanding_units",
                    "blocked_lot_count",
                )
            }
        )
    return summaries


def contain_recall(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Quarantine every affected lot; blocked lots keep the recall open."""
    require_recall_schema(conn)
    with db_module.transaction(conn):
        recall = _recall_row(conn, number)
        _require_status(recall, ("open", "contained"), "contain")
        stamp = now_ts()
        blocked: list[str] = []
        for recall_lot in _lot_rows(conn, int(recall["id"])):
            lot_id = int(recall_lot["lot_id"])
            current = str(recall_lot["current_lot_status"])
            if current == "quarantine":
                outcome = (
                    "already_quarantined"
                    if recall_lot["containment"] == "pending"
                    else str(recall_lot["containment"])
                )
                note_text = str(recall_lot["containment_note"])
            else:
                try:
                    set_lot_status(
                        conn,
                        lot_id=lot_id,
                        status="quarantine",
                        reason=f"recall {recall['number']}: {recall['reason']}",
                        actor=actor,
                    )
                except StateError as exc:
                    outcome, note_text = "blocked", str(exc)
                    blocked.append(str(recall_lot["lot_code"]))
                else:
                    outcome, note_text = "quarantined", ""
            conn.execute(
                "UPDATE recall_lots SET containment = ?, containment_note = ?, "
                "contained_at = ? WHERE id = ?",
                (outcome, note_text, stamp, recall_lot["id"]),
            )
        if blocked:
            audit_recall(
                conn, actor, "contain_blocked", recall["number"], {"blocked_lots": blocked}
            )
        elif str(recall["status"]) == "open":
            conn.execute(
                "UPDATE recalls SET status = 'contained', contained_at = ?, "
                "updated_at = ? WHERE id = ?",
                (stamp, stamp, recall["id"]),
            )
            audit_recall(
                conn,
                actor,
                "contain",
                recall["number"],
                {"affected_lots": len(_lot_rows(conn, int(recall["id"])))},
            )
        return _recall_dict(conn, _recall_row(conn, str(recall["number"])))


def mark_notified(
    conn: sqlite3.Connection,
    number: str,
    *,
    customer_code: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Stamp customer exposures as notified (once; re-runs keep the first)."""
    require_recall_schema(conn)
    with db_module.transaction(conn):
        recall = _recall_row(conn, number)
        _require_status(recall, ("open", "contained"), "mark notified")
        clauses = ["recall_id = ?", "notified_at = ''"]
        params: list[object] = [recall["id"]]
        if customer_code is not None:
            clauses.append("customer_id = ?")
            params.append(
                customer_row(conn, require_str(customer_code, field="customer code"))["id"]
            )
        cursor = conn.execute(
            f"UPDATE recall_exposures SET notified_at = ? "  # noqa: S608
            f"WHERE {' AND '.join(clauses)}",
            [now_ts(), *params],
        )
        audit_recall(
            conn,
            actor,
            "notify",
            recall["number"],
            {"customer_code": customer_code or "", "exposures_notified": cursor.rowcount},
        )
        return _recall_dict(conn, _recall_row(conn, str(recall["number"])))
