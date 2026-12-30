"""Leaf handlers and table columns for the incidents CLI group.

Split from :mod:`frostline.commands_incidents` (which owns argument
registration) so each module stays reviewable. The handlers and
columns are re-exported from ``commands_incidents`` so existing
imports are unchanged.
"""

from __future__ import annotations

from frostline import incidents, incidents_reports
from frostline.command_common import (
    document_handler,
    list_handler,
    report_handler,
    result_handler,
)

INCIDENT_COLUMNS = [
    "number",
    "category",
    "severity",
    "status",
    "title",
    "site_code",
    "chamber_code",
    "occurred_at",
    "open_action_count",
]
ACTION_COLUMNS = ["id", "kind", "description", "owner", "due_date", "status"]
TIMELINE_COLUMNS = ["entry_at", "kind", "author", "body"]
OVERDUE_COLUMNS = [
    "incident_number",
    "incident_severity",
    "id",
    "kind",
    "owner",
    "due_date",
    "days_overdue",
    "description",
]


_create = result_handler(
    incidents.create_incident,
    [
        ("category", "category"),
        ("title", "title"),
        ("severity", "severity"),
        ("description", "description"),
        ("site_code", "site"),
        ("chamber_code", "chamber"),
        ("reported_by", "reported_by"),
        ("occurred_at", "occurred_at"),
        ("reported_at", "reported_at"),
        ("containment", "containment"),
        ("excursion_ref", "excursion_ref"),
        ("claim_ref", "claim_ref"),
        ("work_order_ref", "work_order_ref"),
    ],
)
_list = list_handler(
    incidents.list_incidents,
    INCIDENT_COLUMNS,
    [
        ("status", "status"),
        ("category", "category"),
        ("severity", "severity"),
        ("site_code", "site"),
        ("chamber_code", "chamber"),
        ("search", "search"),
        ("limit", "limit"),
    ],
)
_show = document_handler(
    incidents.get_incident,
    positional=("number",),
    exclude=("timeline", "actions"),
    sections=(
        ("CAPA actions", "actions", ACTION_COLUMNS),
        ("Timeline", "timeline", TIMELINE_COLUMNS),
    ),
)
_investigate = result_handler(incidents.start_investigation, positional=("number",))
_containment = result_handler(
    incidents.record_containment, [("containment", "text")], positional=("number",)
)
_root_cause = result_handler(
    incidents.record_root_cause, [("root_cause", "text")], positional=("number",)
)
_link = result_handler(
    incidents.link_references,
    [
        ("excursion_ref", "excursion_ref"),
        ("claim_ref", "claim_ref"),
        ("work_order_ref", "work_order_ref"),
    ],
    positional=("number",),
)


_timeline_add = result_handler(
    incidents.add_timeline_entry,
    [("body", "body"), ("author", "author"), ("entry_at", "at")],
    positional=("number",),
)
_action_add = result_handler(
    incidents.add_action,
    [
        ("kind", "kind"),
        ("description", "description"),
        ("owner", "owner"),
        ("due_date", "due"),
    ],
    positional=("number",),
)
_action_list = list_handler(
    incidents.list_actions, ACTION_COLUMNS, [("status", "status")], positional=("number",)
)
_action_start = result_handler(incidents.start_action, positional=("action_id",))
_action_complete = result_handler(
    incidents.complete_action,
    [("completion_note", "note"), ("completed_at", "at")],
    positional=("action_id",),
)
_action_cancel = result_handler(
    incidents.cancel_action, [("reason", "reason")], positional=("action_id",)
)
_verify = result_handler(incidents.mark_awaiting_verification, positional=("number",))
_effectiveness = result_handler(
    incidents.record_effectiveness,
    [
        ("result", "result"),
        ("note", "note"),
        ("checked_by", "by"),
        ("checked_at", "at"),
    ],
    positional=("number",),
)
_close = result_handler(
    incidents.close_incident, [("closure_note", "note")], positional=("number",)
)
_cancel = result_handler(incidents.cancel_incident, [("reason", "reason")], positional=("number",))
_report_overdue = report_handler(
    incidents_reports.overdue_actions,
    OVERDUE_COLUMNS,
    rows_key="actions",
    filters=[("as_of", "as_of"), ("owner", "owner")],
)
_report_stats = result_handler(
    incidents_reports.incident_stats,
    [("period_start", "period_from"), ("period_end", "period_to")],
    actor=False,
)
