"""Vehicle-hold core: vocabularies, cleaners, spec, and gate checks.

Split out of ``vehiclehold`` for size; that module keeps the
operator wording and hold signatures and re-exports these
names, so callers see one vehicle-hold module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, holds_service
from frostline.holds_common import hold_cleaners, hold_fields
from frostline.vehiclehold_schema import require_vehiclehold_schema, vehiclehold_present
from frostline.yard_reports_presentation import VEHICLE_STATUSES

Connection = sqlite3.Connection

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "damage",
    "documentation",
    "inspection",
    "other",
)
FIELDS = hold_fields("vehicle_plate", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="vehicle hold",
    incoherent_label="vehicle hold",
    categories=CATEGORIES,
    code_field="vehicle_plate",
    code_label="vehicle plate",
    fields=FIELDS,
)
# The snapshot importer binds the same cleaners by name.
_clean_reason = _CLEANERS.reason
_clean_note = _CLEANERS.note
_clean_review_by = _CLEANERS.review_by
_clean_id = _CLEANERS.id
_clean_category = _CLEANERS.category
_clean_severity = _CLEANERS.severity


_SPEC = holds_service.hold_register(
    table="vehicle_holds",
    code_field="vehicle_plate",
    code_label="vehicle plate",
    label="vehicle hold",
    key_noun="vehicle",
    register_noun="vehicle",
    hold_kind="roadworthiness",
    refuse_tail="the vehicle must not be dispatched, loaded, or moved",
    status_label="vehicle hold status",
    register_table="yard_vehicles",
    register_key="plate",
    register_statuses=VEHICLE_STATUSES,
    blocked_status="retired",
    judge_all_rows=True,
    require_schema=require_vehiclehold_schema,
    schema_present=vehiclehold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("vehicle_hold", "vehicle_hold"),
)


def refuse_if_vehicle_held(conn: Connection, vehicle_plate: str) -> None:
    """Refuse dispatching a vehicle under a hold.

    For dispatch, loading, and yard-move services to call
    inside their transaction. A database from before the
    vehicle-hold migration has no table and uses vehicles as
    before; when the table exists its rows are judged
    fail-closed, so a corrupt stored hold blocks rather than
    vanishing. The plate is judged and canonicalised here, so
    a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, vehicle_plate)


def check_vehicle_hold(conn: Connection, vehicle_plate: str) -> dict[str, Any]:
    """Is the vehicle under a roadworthiness hold right now, and which hold?"""
    return holds_service.check_hold(_SPEC, conn, vehicle_plate)
