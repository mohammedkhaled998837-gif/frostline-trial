"""Quality hold for failed tempering jobs.

Split from :mod:`frostline.tempering` at the failure seam: when a
job fails, every line is flagged held and its lot quarantined
through the inventory transition where allowed. A lot that cannot
transition (reserved units) keeps the hold flag with
``lot_quarantined`` false, reported per line rather than hidden.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import StateError
from frostline.inventory_lots import set_lot_status
from frostline.tempering_reports import job_lines

Record = dict[str, Any]

_audit = audit.entity_recorder("tempering_job", "tempering")


def _apply_quality_hold(
    conn: sqlite3.Connection, row: sqlite3.Row, *, actor: str | None
) -> list[Record]:
    """Flag every line held; quarantine lots where the transition allows."""
    held: list[Record] = []
    for line in job_lines(conn, int(row["id"])):
        lot_id = int(line["lot_id"])
        quarantined = line["lot_status"] == "quarantine"
        if line["lot_status"] == "available":
            try:
                set_lot_status(
                    conn,
                    lot_id=lot_id,
                    status="quarantine",
                    reason=f"tempering job {row['number']} failed",
                    actor=actor,
                )
                quarantined = True
            except StateError:
                quarantined = False
        conn.execute(
            "UPDATE tempering_job_lines SET quality_hold = 1, lot_quarantined = ? WHERE id = ?",
            (1 if quarantined else 0, line["id"]),
        )
        held.append(
            {"lot_id": lot_id, "lot_code": line["lot_code"], "lot_quarantined": quarantined}
        )
    return held


def _fail_inside(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    reason: str,
    finished: str,
    achieved_milli: int | None,
    actor: str | None,
) -> None:
    held = _apply_quality_hold(conn, row, actor=actor)
    conn.execute(
        "UPDATE tempering_jobs SET status = 'failed', finished_at = ?, "
        "achieved_core_milli = ?, charge_cents = 0, failure_reason = ? WHERE id = ?",
        (finished, achieved_milli, reason, row["id"]),
    )
    _audit(conn, actor, "fail", str(row["number"]), {"reason": reason, "held_lots": held})
