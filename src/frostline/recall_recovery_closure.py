"""Recall closure and cancellation.

Split from :mod:`frostline.recall_recovery` (which owns recovery
accounting) so each module stays reviewable. Closure refuses to
paper over outstanding units without an explicit write-off, and
cancellation is only for a recall that contained and recovered
nothing.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import StateError
from frostline.recall import audit_recall
from frostline.recall_common import (
    _exposure_rows,
    _recall_dict,
    _recall_row,
    _require_status,
    exposure_dict,
    require_str,
)
from frostline.recall_schema import require_recall_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text, require_text


def close_recall(
    conn: sqlite3.Connection,
    number: str,
    *,
    write_off_reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Close a contained recall once shipped units are accounted for."""
    require_recall_schema(conn)
    clean_write_off = optional_text(
        require_str(write_off_reason, field="write-off reason"), field="write-off reason"
    )
    with db_module.transaction(conn):
        recall = _recall_row(conn, number)
        _require_status(recall, ("contained",), "close")
        exposures = _exposure_rows(conn, int(recall["id"]))
        outstanding = sum(
            int(item["outstanding_units"]) for item in (exposure_dict(r) for r in exposures)
        )
        if outstanding and not clean_write_off:
            raise StateError(
                f"recall {recall['number']} still has {outstanding} shipped "
                "units unaccounted for; record recoveries or close with a "
                "write-off reason"
            )
        stamp = now_ts()
        if outstanding:
            for row in exposures:
                item = exposure_dict(row)
                if not item["outstanding_units"]:
                    continue
                conn.execute(
                    "UPDATE recall_exposures SET written_off_units = "
                    "written_off_units + ? WHERE id = ?",
                    (item["outstanding_units"], row["id"]),
                )
                conn.execute(
                    "INSERT INTO recall_recoveries (recall_id, exposure_id, "
                    "kind, qty_units, reference, reason, recorded_by, "
                    "recorded_at) VALUES (?, ?, 'written_off', ?, '', ?, ?, ?)",
                    (
                        recall["id"],
                        row["id"],
                        item["outstanding_units"],
                        clean_write_off,
                        actor_name(actor),
                        stamp,
                    ),
                )
        conn.execute(
            "UPDATE recalls SET status = 'closed', closed_at = ?, "
            "write_off_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, clean_write_off, stamp, recall["id"]),
        )
        audit_recall(
            conn,
            actor,
            "close",
            recall["number"],
            {"written_off_units": outstanding, "write_off_reason": clean_write_off},
        )
        return _recall_dict(conn, _recall_row(conn, str(recall["number"])))


def cancel_recall(
    conn: sqlite3.Connection, number: str, *, reason: str, actor: str | None = None
) -> dict[str, Any]:
    """Cancel an open recall that has contained and recovered nothing."""
    require_recall_schema(conn)
    clean_reason = require_text(require_str(reason, field="reason"), field="reason")
    with db_module.transaction(conn):
        recall = _recall_row(conn, number)
        _require_status(recall, ("open",), "cancel")
        quarantined = conn.execute(
            "SELECT COUNT(*) AS n FROM recall_lots WHERE recall_id = ? "
            "AND containment = 'quarantined'",
            (recall["id"],),
        ).fetchone()
        if quarantined is not None and int(quarantined["n"]):
            raise StateError(
                f"recall {recall['number']} already quarantined lots; "
                "contain and close it instead of cancelling, so the "
                "quarantine decision stays on record"
            )
        recoveries = conn.execute(
            "SELECT COUNT(*) AS n FROM recall_recoveries WHERE recall_id = ?",
            (recall["id"],),
        ).fetchone()
        if recoveries is not None and int(recoveries["n"]):
            raise StateError(
                f"recall {recall['number']} already has recorded recoveries; "
                "contain and close it instead of cancelling"
            )
        stamp = now_ts()
        conn.execute(
            "UPDATE recalls SET status = 'cancelled', cancelled_at = ?, "
            "note = CASE WHEN note = '' THEN ? ELSE note || '; ' || ? END, "
            "updated_at = ? WHERE id = ?",
            (
                stamp,
                f"cancelled: {clean_reason}",
                f"cancelled: {clean_reason}",
                stamp,
                recall["id"],
            ),
        )
        audit_recall(conn, actor, "cancel", recall["number"], {"reason": clean_reason})
        return _recall_dict(conn, _recall_row(conn, str(recall["number"])))
