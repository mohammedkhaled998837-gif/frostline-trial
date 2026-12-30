"""Dock door access holds: the register definition.

Split out of :mod:`frostline.doorhold`, which keeps the public
operations and re-exports the names here, so callers may import
them from either module. This module owns the vocabulary
(categories, severities, door statuses, field order), the
cleaners the snapshot importer spells its judgements with, the
fail-closed presentation of a stored hold, and the register
specification the shared hold service acts on.
"""

from __future__ import annotations

from frostline import audit, holds_service
from frostline.doorhold_schema import doorhold_present, require_doorhold_schema
from frostline.holds_common import SEVERITIES as SEVERITIES  # noqa: PLC0414
from frostline.holds_common import hold_cleaners, hold_fields

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "damage",
    "security",
    "contamination",
    "other",
)
DOOR_STATUSES: tuple[str, ...] = ("active", "maintenance", "retired")
FIELDS = hold_fields("door_code", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="door hold",
    incoherent_label="dock door access hold",
    categories=CATEGORIES,
    code_field="door_code",
    code_label="door code",
    fields=FIELDS,
)

_SPEC = holds_service.hold_register(
    table="dock_door_holds",
    code_field="door_code",
    code_label="door code",
    label="dock door access hold",
    key_noun="door",
    register_noun="dock door",
    hold_kind="access",
    refuse_tail="bookings and truck movements must not proceed",
    status_label="door hold status",
    register_table="dock_doors",
    register_statuses=DOOR_STATUSES,
    blocked_status="retired",
    judge_all_rows=True,
    require_schema=require_doorhold_schema,
    schema_present=doorhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("dock_door_hold", "door_hold"),
)
