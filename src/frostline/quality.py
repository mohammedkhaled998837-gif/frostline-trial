"""Quality / HACCP: checklists, scheduled inspections, and reports.

A checklist is a reusable template of checks (a door-seal look, a probe
temperature that must stay inside a range, a sanitizer concentration).
An inspection is one scheduled run of a checklist against a chamber or
a named area; recording each item's outcome is the evidence, and
completing an inspection with any failed item raises a nonconformance
per failure (see ``quality_actions``) so a bad reading can never just
sit in a logbook.

Measured values are exact integer milli-units (``-18500`` for -18.5 C,
``250000`` for 250 ppm), the same convention temperatures use
everywhere else in Frostline: no float ever decides pass or fail.

The implementation is split by workflow: ``quality_common`` (shared
vocabulary and lookups), ``quality_checklists`` (templates),
``quality_inspections`` (scheduling and read views), and
``quality_reports`` (lists and summary). This module re-exports the
public surface so callers keep one import.
"""

from __future__ import annotations

from frostline.quality_checklists import (
    add_checklist_item,
    create_checklist,
    get_checklist,
    list_checklists,
    retire_checklist,
)
from frostline.quality_common import (
    ACTION_STATUSES,
    CHECK_TYPES,
    INSPECTION_STATUSES,
    MAX_RECURRING_OCCURRENCES,
    NCR_STATUSES,
    OPEN_ACTION_STATUSES,
    OPEN_NCR_STATUSES,
    SEVERITIES,
    fetch_all,
    fetch_one,
    get_inspection_row,
    insert_nonconformance,
    next_ncr_number,
    resolve_chamber,
    resolve_checklist,
)
from frostline.quality_inspections import (
    due_inspections,
    get_inspection,
    list_inspections,
    schedule_inspection,
    schedule_recurring_inspections,
)
from frostline.quality_reports import (
    list_corrective_actions,
    list_nonconformances,
    quality_summary,
)

__all__ = [
    "ACTION_STATUSES",
    "CHECK_TYPES",
    "INSPECTION_STATUSES",
    "MAX_RECURRING_OCCURRENCES",
    "NCR_STATUSES",
    "OPEN_ACTION_STATUSES",
    "OPEN_NCR_STATUSES",
    "SEVERITIES",
    "add_checklist_item",
    "create_checklist",
    "due_inspections",
    "fetch_all",
    "fetch_one",
    "get_checklist",
    "get_inspection",
    "get_inspection_row",
    "insert_nonconformance",
    "list_checklists",
    "list_corrective_actions",
    "list_inspections",
    "list_nonconformances",
    "next_ncr_number",
    "quality_summary",
    "resolve_chamber",
    "resolve_checklist",
    "retire_checklist",
    "schedule_inspection",
    "schedule_recurring_inspections",
]
