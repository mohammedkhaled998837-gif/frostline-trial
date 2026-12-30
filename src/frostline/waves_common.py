"""Shared wave lookups, presentation, and status derivation.

Split from :mod:`frostline.waves` so planning/release and picking
(:mod:`frostline.waves_picking`) resolve waves and members the same
way, and so member/wave status is always re-derived from the order
rows by one function instead of being maintained by hand in several
places.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import NotFoundError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import require_code

WAVE_STATUSES = ("planned", "released", "picking", "completed", "cancelled")
MEMBER_STATUSES = ("pending", "reserved", "failed", "picking", "done", "removed")

audit_wave = audit.entity_recorder("wave", "wave")


def require_str(value: object, *, field: str) -> str:
    """Reject non-text input at the boundary with a typed error."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    return value


def _wave_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(require_str(number, field="wave number"), field="wave number")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM picking_waves WHERE UPPER(number) = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("picking wave", normalized)
    return row


def _members(conn: sqlite3.Connection, wave_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT wo.*, o.reference AS order_reference, o.status AS order_status, "
            "c.code AS customer_code "
            "FROM wave_orders wo "
            "JOIN orders o ON o.id = wo.order_id "
            "JOIN customers c ON c.id = o.customer_id "
            "WHERE wo.wave_id = ? ORDER BY wo.id",
            (wave_id,),
        )
    )


def _member_units(conn: sqlite3.Connection, order_id: int) -> dict[str, int]:
    row = conn.execute(
        "SELECT COALESCE(SUM(ol.qty_ordered), 0) AS ordered, "
        "COALESCE(SUM(ol.qty_picked), 0) AS picked, "
        "COALESCE(SUM(ol.qty_shipped), 0) AS shipped "
        "FROM order_lines ol WHERE ol.order_id = ?",
        (order_id,),
    ).fetchone()
    reserved = conn.execute(
        "SELECT COALESCE(SUM(a.qty_units), 0) AS n FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "WHERE ol.order_id = ? AND a.status = 'reserved'",
        (order_id,),
    ).fetchone()
    return {
        "qty_ordered": int(row["ordered"]),
        "qty_picked": int(row["picked"]),
        "qty_shipped": int(row["shipped"]),
        "qty_reserved": int(reserved["n"]),
    }


def _wave_dict(conn: sqlite3.Connection, wave: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(wave)
    members: list[dict[str, Any]] = []
    for member in _members(conn, int(wave["id"])):
        entry = row_to_dict(member)
        entry.update(_member_units(conn, int(member["order_id"])))
        members.append(entry)
    result["orders"] = members
    result["order_count"] = len([m for m in members if m["status"] != "removed"])
    result["qty_ordered"] = sum(m["qty_ordered"] for m in members if m["status"] != "removed")
    result["qty_picked"] = sum(m["qty_picked"] for m in members if m["status"] != "removed")
    return result


def _complete_wave_row(
    conn: sqlite3.Connection, wave: sqlite3.Row, *, actor: str | None, orders_done: int
) -> None:
    """Stamp a wave completed and audit it, inside the caller's txn."""
    conn.execute(
        "UPDATE picking_waves SET status = 'completed', completed_at = ? WHERE id = ?",
        (now_ts(), wave["id"]),
    )
    audit_wave(conn, actor, "complete", wave["number"], {"orders_done": orders_done})


def _sync_wave(conn: sqlite3.Connection, wave: sqlite3.Row, *, actor: str | None) -> None:
    """Re-derive member and wave status from the order rows.

    Runs inside the caller's transaction after any pick, removal, or
    completion check, so external order changes (packed at the bench,
    cancelled by the office) are reflected the next time the wave is
    touched.
    """
    if wave["status"] in ("completed", "cancelled"):
        return
    members = _members(conn, int(wave["id"]))
    active = [m for m in members if m["status"] != "removed"]
    for member in active:
        units = _member_units(conn, int(member["order_id"]))
        derived: str | None = None
        if member["order_status"] == "cancelled":
            derived = "removed"
        elif member["order_status"] in ("packed", "shipped", "delivered") or (
            units["qty_ordered"] > 0
            and units["qty_picked"] >= units["qty_ordered"]
            and units["qty_reserved"] == 0
        ):
            derived = "done"
        elif member["order_status"] == "picking" and member["status"] in (
            "reserved",
            "picking",
        ):
            derived = "picking"
        if derived is not None and derived != member["status"]:
            extra = ""
            if derived == "removed":
                extra = ", removed_at = ?, remove_reason = 'order cancelled'"
                conn.execute(
                    f"UPDATE wave_orders SET status = ?{extra} WHERE id = ?",  # noqa: S608
                    (derived, now_ts(), member["id"]),
                )
            else:
                conn.execute(
                    "UPDATE wave_orders SET status = ? WHERE id = ?", (derived, member["id"])
                )
    members = _members(conn, int(wave["id"]))
    active = [m for m in members if m["status"] != "removed"]
    if active and all(m["status"] == "done" for m in active):
        _complete_wave_row(conn, wave, actor=actor, orders_done=len(active))
    elif wave["status"] == "released" and any(m["status"] == "picking" for m in active):
        conn.execute("UPDATE picking_waves SET status = 'picking' WHERE id = ?", (wave["id"],))
