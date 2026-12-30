"""Visitor CLI handlers and their table columns."""

from __future__ import annotations

from frostline import visitors, visitors_reports
from frostline.command_common import report_handler, result_handler

VISIT_COLUMNS = [
    "number",
    "visitor_name",
    "company_code",
    "site_code",
    "host",
    "status",
    "expected_from",
    "expected_until",
    "badge_number",
]
ON_SITE_COLUMNS = [
    "number",
    "visitor_name",
    "company_code",
    "site_code",
    "host",
    "badge_number",
    "checked_in_at",
    "minutes_on_site",
]
OVERSTAY_COLUMNS = [*ON_SITE_COLUMNS, "expected_until", "minutes_overdue"]
HISTORY_COLUMNS = [*VISIT_COLUMNS, "checked_in_at", "checked_out_at", "minutes_on_site"]


_visit_add = result_handler(
    visitors.pre_register,
    [
        ("visitor_name", "visitor_name"),
        ("host", "host"),
        ("purpose", "purpose"),
        ("company_code", "company"),
        ("site_code", "site"),
        ("expected_from", "expected_from"),
        ("expected_until", "expected_until"),
        ("escort_required", "escort"),
        ("vehicle_plate", "vehicle"),
    ],
)
_walk_in = result_handler(
    visitors.walk_in,
    [
        ("visitor_name", "visitor_name"),
        ("host", "host"),
        ("purpose", "purpose"),
        ("badge_number", "badge"),
        ("company_code", "company"),
        ("site_code", "site"),
        ("expected_until", "expected_until"),
        ("escort_required", "escort"),
        ("vehicle_plate", "vehicle"),
        ("at", "at"),
        ("induction", "induction"),
    ],
)
_visit_show = result_handler(visitors.get_visit, positional=("number",), actor=False)
_visit_induction = result_handler(
    visitors.acknowledge_induction, [("at", "at")], positional=("number",)
)
_visit_check_in = result_handler(
    visitors.check_in,
    [("badge_number", "badge"), ("at", "at"), ("induction", "induction")],
    positional=("number",),
)
_visit_check_out = result_handler(visitors.check_out, [("at", "at")], positional=("number",))
_visit_cancel = result_handler(
    visitors.cancel_visit, [("reason", "reason")], positional=("number",)
)
_visit_no_show = result_handler(
    visitors.mark_no_show, [("reason", "reason")], positional=("number",)
)
_report_on_site = report_handler(
    visitors_reports.on_site_report,
    ON_SITE_COLUMNS,
    rows_key="visits",
    filters=[("site_code", "site"), ("as_of", "as_of")],
)
_report_overstays = report_handler(
    visitors_reports.overstay_report,
    OVERSTAY_COLUMNS,
    rows_key="overstays",
    filters=[("site_code", "site"), ("as_of", "as_of"), ("grace_minutes", "grace_minutes")],
)
_report_history = report_handler(
    visitors_reports.visit_history,
    HISTORY_COLUMNS,
    rows_key="visits",
    filters=[
        ("period_start", "period_from"),
        ("period_end", "period_to"),
        ("company_code", "company"),
        ("site_code", "site"),
        ("limit", "limit"),
    ],
)
