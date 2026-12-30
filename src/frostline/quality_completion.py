"""Inspection completion and cancellation.

Completing an inspection raises one nonconformance per failed item in
the same transaction: the NCRs inherit the item's severity and any
lot/excursion link recorded with the failing result, so corrective
action starts from evidence. Re-exported from
:mod:`frostline.quality_actions`, which remains the public entry
point for inspection execution.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import StateError
from frostline.quality_common import (
    fetch_all,
    fetch_one,
    get_inspection_row,
    insert_nonconformance,
)
from frostline.quality_inspections import get_inspection
from frostline.quality_schema import require_quality_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text

_audit = audit.entity_recorder("quality_inspection", "quality.inspection")


def complete_inspection(
    conn: sqlite3.Connection,
    inspection_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Close an inspection, raising one NCR per failed item.

    Every required item must have an outcome first. The NCRs inherit the
    item's severity and any lot/excursion link recorded with the failing
    result, so corrective action starts from evidence.
    """
    require_quality_schema(conn)
    clean_note = optional_text(note, field="completion note")
    with transaction(conn):
        inspection = get_inspection_row(conn, inspection_id)
        if inspection["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"inspection {inspection_id} is {inspection['status']}; it cannot be completed"
            )
        missing = fetch_all(
            conn,
            "SELECT i.position FROM quality_checklist_items i "
            "LEFT JOIN quality_inspection_results r "
            "ON r.item_id = i.id AND r.inspection_id = ? "
            "WHERE i.checklist_id = ? AND i.required = 1 AND r.id IS NULL ORDER BY i.position",
            (inspection_id, int(inspection["checklist_id"])),
        )
        if missing:
            positions = ", ".join(str(row["position"]) for row in missing)
            raise StateError(
                f"inspection {inspection_id} still lacks outcomes for required "
                f"item(s) {positions}; record them before completing"
            )
        failures = fetch_all(
            conn,
            "SELECT r.*, i.prompt, i.severity_on_fail, i.unit FROM quality_inspection_results r "
            "JOIN quality_checklist_items i ON i.id = r.item_id "
            "WHERE r.inspection_id = ? AND r.outcome = 'fail' ORDER BY i.position",
            (inspection_id,),
        )
        result = "fail" if failures else "pass"
        conn.execute(
            "UPDATE quality_inspections SET status = 'completed', result = ?, "
            "completed_at = ?, completed_by = ?, note = ? WHERE id = ?",
            (result, now_ts(), actor_name(actor), clean_note, inspection_id),
        )
        checklist = fetch_one(
            conn,
            "SELECT code FROM quality_checklists WHERE id = ?",
            (int(inspection["checklist_id"]),),
        )
        checklist_code = str(checklist["code"]) if checklist else ""
        raised: list[int] = []
        for failure in failures:
            bits = [f"Checklist {checklist_code}, inspection {inspection_id}."]
            if failure["measured_milli"] is not None:
                bits.append(
                    f"Measured {failure['measured_milli']} milli-units"
                    + (f" ({failure['unit']})" if failure["unit"] else "")
                    + "."
                )
            if failure["observed"]:
                bits.append(f"Observed: {failure['observed']}.")
            if failure["note"]:
                bits.append(str(failure["note"]))
            raised.append(
                insert_nonconformance(
                    conn,
                    source="inspection",
                    severity=str(failure["severity_on_fail"]),
                    title=f"Failed check: {failure['prompt']}",
                    description=" ".join(bits),
                    raised_by=actor_name(actor),
                    inspection_id=inspection_id,
                    result_id=int(failure["id"]),
                    chamber_id=(
                        int(inspection["chamber_id"])
                        if inspection["chamber_id"] is not None
                        else None
                    ),
                    lot_id=int(failure["lot_id"]) if failure["lot_id"] is not None else None,
                    excursion_id=(
                        int(failure["excursion_id"])
                        if failure["excursion_id"] is not None
                        else None
                    ),
                )
            )
        _audit(
            conn,
            actor,
            "complete",
            inspection_id,
            {"result": result, "failures": len(failures), "ncr_ids": raised},
        )
    payload = get_inspection(conn, inspection_id)
    payload["raised_ncr_ids"] = raised
    return payload


def cancel_inspection(
    conn: sqlite3.Connection,
    inspection_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    require_quality_schema(conn)
    clean_note = optional_text(note, field="cancellation note")
    with transaction(conn):
        inspection = get_inspection_row(conn, inspection_id)
        if inspection["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"inspection {inspection_id} is {inspection['status']}; it cannot be cancelled"
            )
        conn.execute(
            "UPDATE quality_inspections SET status = 'cancelled', note = ? WHERE id = ?",
            (clean_note, inspection_id),
        )
        _audit(conn, actor, "cancel", inspection_id, {"note": clean_note})
    return get_inspection(conn, inspection_id)
