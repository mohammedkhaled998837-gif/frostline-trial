"""Scheduled inspections: planning runs and reading their evidence.

An inspection is one scheduled run of a checklist against a chamber or
a named area. Scheduling lives here and the read views live in
``quality_inspection_views``; recording outcomes and completing a run
is ``quality_actions``, because a failed item raises a nonconformance
as part of the same workflow.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.db import transaction
from frostline.errors import StateError, ValidationError
from frostline.quality_common import (
    MAX_RECURRING_OCCURRENCES,
    audit_inspection,
    resolve_chamber,
    resolve_checklist,
)
from frostline.quality_schema import require_quality_schema
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import optional_text, require_int_range


def _resolve_target(
    conn: sqlite3.Connection, chamber_code: str | None, area: str | None
) -> tuple[int | None, str]:
    if chamber_code is not None and area is not None and area.strip():
        raise ValidationError("give either a chamber or an area, not both")
    if chamber_code is not None:
        chamber = resolve_chamber(conn, chamber_code)
        if chamber["status"] == "decommissioned":
            raise StateError(
                f"chamber {chamber['code']} is decommissioned; inspections belong elsewhere"
            )
        return int(chamber["id"]), ""
    clean_area = optional_text(area, field="inspection area", max_length=120)
    if not clean_area:
        raise ValidationError("an inspection needs a chamber code or an area name")
    return None, clean_area


def schedule_inspection(
    conn: sqlite3.Connection,
    *,
    checklist_code: str,
    scheduled_for: str,
    chamber_code: str | None = None,
    area: str | None = None,
    assigned_to: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Schedule one inspection run of a checklist for a date."""
    require_quality_schema(conn)
    due = parse_date(scheduled_for, field="scheduled date")
    assignee = optional_text(assigned_to, field="assigned to", max_length=80)
    with transaction(conn):
        checklist = resolve_checklist(conn, checklist_code)
        if checklist["status"] != "active":
            raise StateError(f"checklist {checklist['code']} is retired; schedule its successor")
        chamber_id, clean_area = _resolve_target(conn, chamber_code, area)
        cursor = conn.execute(
            "INSERT INTO quality_inspections (checklist_id, chamber_id, area, scheduled_for, "
            "assigned_to, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (int(checklist["id"]), chamber_id, clean_area, format_date(due), assignee, now_ts()),
        )
        inspection_id = int(cursor.lastrowid or 0)
        audit_inspection(
            conn,
            actor,
            "schedule",
            inspection_id,
            {
                "checklist": str(checklist["code"]),
                "scheduled_for": format_date(due),
                "chamber_id": chamber_id,
                "area": clean_area,
            },
        )
    return get_inspection(conn, inspection_id)


def schedule_recurring_inspections(
    conn: sqlite3.Connection,
    *,
    checklist_code: str,
    first_date: str,
    interval_days: int,
    occurrences: int,
    chamber_code: str | None = None,
    area: str | None = None,
    assigned_to: str | None = None,
    actor: str | None = None,
) -> list[dict[str, Any]]:
    """Schedule a fixed series (daily probe checks, weekly audits) at once."""
    require_quality_schema(conn)
    require_int_range(interval_days, field="interval days", minimum=1, maximum=366)
    require_int_range(
        occurrences, field="occurrences", minimum=1, maximum=MAX_RECURRING_OCCURRENCES
    )
    start = parse_date(first_date, field="first scheduled date")
    return [
        schedule_inspection(
            conn,
            checklist_code=checklist_code,
            scheduled_for=format_date(start + timedelta(days=offset * interval_days)),
            chamber_code=chamber_code,
            area=area,
            assigned_to=assigned_to,
            actor=actor,
        )
        for offset in range(occurrences)
    ]


# Read views live in ``quality_inspection_views`` (split for size);
# re-exported here so callers see one inspections module. The
# ``get_inspection`` binding is load-bearing: ``schedule_inspection``
# above calls it, resolved at call time after this import runs.
from frostline.quality_inspection_views import (  # noqa: E402
    _INSPECTION_SELECT as _INSPECTION_SELECT,  # noqa: PLC0414
)
from frostline.quality_inspection_views import due_inspections as due_inspections  # noqa: E402, PLC0414
from frostline.quality_inspection_views import get_inspection as get_inspection  # noqa: E402, PLC0414
from frostline.quality_inspection_views import list_inspections as list_inspections  # noqa: E402, PLC0414
