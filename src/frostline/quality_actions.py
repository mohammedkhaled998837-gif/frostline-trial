"""Quality follow-through: inspection execution and failure records.

Recording outcomes lives here; completing and cancelling inspections
live in ``quality_completion`` because a failed check raises a
nonconformance as part of the same workflow: the NCRs inherit the
item's severity and any lot/excursion link recorded with the failing
result, so corrective action starts from evidence. The
nonconformance and corrective-action lifecycle itself is
``quality_ncr``; this module re-exports both so callers keep one
import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.counts_common import resolve_lot
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.quality_common import (
    OPEN_ACTION_STATUSES,
    OPEN_NCR_STATUSES,
    fetch_one,
    get_inspection_row,
)
from frostline.quality_completion import cancel_inspection, complete_inspection
from frostline.quality_inspections import get_inspection
from frostline.quality_ncr import (
    add_corrective_action,
    cancel_corrective_action,
    close_nonconformance,
    complete_corrective_action,
    contain_nonconformance,
    get_nonconformance,
    raise_nonconformance,
    reject_corrective_action,
    start_corrective_action,
    verify_corrective_action,
    void_nonconformance,
)
from frostline.quality_schema import require_quality_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_positive_int,
)

_audit = audit.entity_recorder("quality_inspection", "quality.inspection")

__all__ = [
    "OPEN_ACTION_STATUSES",
    "OPEN_NCR_STATUSES",
    "add_corrective_action",
    "cancel_corrective_action",
    "cancel_inspection",
    "close_nonconformance",
    "complete_corrective_action",
    "complete_inspection",
    "contain_nonconformance",
    "get_nonconformance",
    "raise_nonconformance",
    "record_result",
    "reject_corrective_action",
    "start_corrective_action",
    "start_inspection",
    "verify_corrective_action",
    "void_nonconformance",
]


def start_inspection(
    conn: sqlite3.Connection, inspection_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    require_quality_schema(conn)
    with transaction(conn):
        row = get_inspection_row(conn, inspection_id)
        if row["status"] != "scheduled":
            raise StateError(
                f"inspection {inspection_id} is {row['status']}; "
                "only a scheduled inspection can be started"
            )
        conn.execute(
            "UPDATE quality_inspections SET status = 'in_progress', started_at = ? WHERE id = ?",
            (now_ts(), inspection_id),
        )
        _audit(conn, actor, "start", inspection_id)
    return get_inspection(conn, inspection_id)


def _judge_outcome(item: sqlite3.Row, outcome: str | None, measured_milli: int | None) -> str:
    if item["check_type"] == "numeric":
        if measured_milli is None:
            # A numeric check is evidence of a measurement: pass/fail
            # without the measured value proves nothing. Only an
            # explicit na (refused later for required items) may omit
            # the reading.
            if (
                outcome is not None
                and require_choice(outcome, ("pass", "fail", "na"), field="outcome") == "na"
            ):
                return "na"
            raise ValidationError(
                f"item {item['position']} ({item['prompt']}) is numeric; record a measured value"
            )
        if isinstance(measured_milli, bool) or not isinstance(measured_milli, int):
            raise ValidationError(
                f"measured value must be integer milli-units, got {measured_milli!r}"
            )
        judged = "pass"
        if item["min_milli"] is not None and measured_milli < int(item["min_milli"]):
            judged = "fail"
        if item["max_milli"] is not None and measured_milli > int(item["max_milli"]):
            judged = "fail"
        if outcome is not None:
            stated = require_choice(outcome, ("pass", "fail", "na"), field="outcome")
            if stated != judged:
                raise ValidationError(
                    f"measured {measured_milli} milli-units judges {judged} against item "
                    f"{item['position']}, not {stated}; fix the reading or the outcome"
                )
        return judged
    if measured_milli is not None:
        raise ValidationError(
            f"item {item['position']} ({item['prompt']}) is a yes/no "
            "check; it takes an outcome, not a measured value"
        )
    if outcome is None:
        raise ValidationError(
            f"item {item['position']} ({item['prompt']}) needs a pass, fail, or na outcome"
        )
    return require_choice(outcome, ("pass", "fail", "na"), field="outcome")


def record_result(
    conn: sqlite3.Connection,
    inspection_id: int,
    *,
    item_position: int,
    outcome: str | None = None,
    measured_milli: int | None = None,
    observed: str | None = None,
    lot_reference: str | int | None = None,
    excursion_id: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record (or correct) one item's outcome on an open inspection.

    Numeric items are judged from the measured value; a stated outcome
    that disagrees with the measurement is rejected rather than stored,
    because the pair would contradict itself as evidence. Recording the
    first result starts a scheduled inspection.
    """
    require_quality_schema(conn)
    require_positive_int(item_position, field="item position")
    clean_observed = optional_text(observed, field="observed value", max_length=200)
    clean_note = optional_text(note, field="result note")
    with transaction(conn):
        inspection = get_inspection_row(conn, inspection_id)
        if inspection["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"inspection {inspection_id} is {inspection['status']}; "
                "results can no longer be recorded"
            )
        item = fetch_one(
            conn,
            "SELECT * FROM quality_checklist_items WHERE checklist_id = ? AND position = ?",
            (int(inspection["checklist_id"]), item_position),
        )
        if item is None:
            raise NotFoundError("checklist item position", item_position)
        judged = _judge_outcome(item, outcome, measured_milli)
        if judged == "na" and int(item["required"]) == 1:
            raise ValidationError(
                f"item {item_position} ({item['prompt']}) is required; it cannot be marked na"
            )
        lot_id = int(resolve_lot(conn, lot_reference)["id"]) if lot_reference is not None else None
        if excursion_id is not None:
            require_positive_int(excursion_id, field="excursion id")
            if fetch_one(conn, "SELECT id FROM excursions WHERE id = ?", (excursion_id,)) is None:
                raise NotFoundError("excursion", excursion_id)
        if inspection["status"] == "scheduled":
            conn.execute(
                "UPDATE quality_inspections SET status = 'in_progress', "
                "started_at = ? WHERE id = ?",
                (now_ts(), inspection_id),
            )
        conn.execute(
            "INSERT INTO quality_inspection_results (inspection_id, item_id, outcome, "
            "measured_milli, observed, lot_id, excursion_id, note, recorded_by, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(inspection_id, item_id) DO UPDATE SET outcome = excluded.outcome, "
            "measured_milli = excluded.measured_milli, observed = excluded.observed, "
            "lot_id = excluded.lot_id, excursion_id = excluded.excursion_id, "
            "note = excluded.note, recorded_by = excluded.recorded_by, "
            "recorded_at = excluded.recorded_at",
            (
                inspection_id,
                int(item["id"]),
                judged,
                measured_milli,
                clean_observed,
                lot_id,
                excursion_id,
                clean_note,
                actor_name(actor),
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "record",
            inspection_id,
            {"position": item_position, "outcome": judged, "measured_milli": measured_milli},
        )
    return get_inspection(conn, inspection_id)
