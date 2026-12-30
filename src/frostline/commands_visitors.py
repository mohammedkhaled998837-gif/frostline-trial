"""CLI group: visitors (visitor and contractor management).

Examples:
    frostline visitors company add COOLFIX "CoolFix Refrigeration" \\
        --insurance-expiry 2027-03-31 --insurance-ref POL-881
    frostline visitors company approve COOLFIX
    frostline visitors visit add "Sam Reed" --host jo --purpose "Compressor service" \\
        --company COOLFIX --site NORTH --from 2026-12-27T08:00:00Z \\
        --until 2026-12-27T16:00:00Z
    frostline visitors visit check-in VIS-2026-0001 --badge B-12 --induction
    frostline visitors visit check-out VIS-2026-0001
    frostline visitors report on-site
    frostline visitors report overstays --grace-minutes 30
    frostline visitors report compliance --within-days 45

A company must be approved, and a contractor's insurance unexpired,
before its people can check in; the gate is judged at check-in.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import visitors
from frostline.command_common import group, leaf, list_handler
from frostline.visitors import VISIT_STATUSES


def _add_visit_booking_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("visitor_name")
    parser.add_argument("--host", required=True, help="employee hosting the visit")
    parser.add_argument("--purpose", required=True)
    parser.add_argument("--company", help="visitor company code")
    parser.add_argument("--site", help="site code")
    parser.add_argument("--escort", action="store_true", help="escort required on site")
    parser.add_argument("--vehicle", default="", help="vehicle plate")


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "visitors", "visitor and contractor management")
    _register_companies(leaves)
    _register_visits(leaves)
    report = group(leaves, "report", "on-site board, overstays, history, compliance")
    on_site = leaf(report, "on-site", "visitors currently checked in", _report_on_site)
    on_site.add_argument("--site", help="only this site code")
    on_site.add_argument("--as-of", help="judge as of this UTC ISO time (default: now)")
    overstays = leaf(
        report, "overstays", "checked-in visits past expected departure", _report_overstays
    )
    overstays.add_argument("--site", help="only this site code")
    overstays.add_argument("--as-of", help="judge as of this UTC ISO time (default: now)")
    overstays.add_argument("--grace-minutes", type=int, default=0)
    history = leaf(report, "history", "visits expected in a period", _report_history)
    history.add_argument(
        "--from", dest="period_from", required=True, help="period start YYYY-MM-DD"
    )
    history.add_argument("--to", dest="period_to", required=True, help="period end YYYY-MM-DD")
    history.add_argument("--company", help="only this company code")
    history.add_argument("--site", help="only this site code")
    history.add_argument("--limit", type=int, default=500)
    compliance = leaf(
        report, "compliance", "which companies may send people on site", _report_compliance
    )
    compliance.add_argument("--as-of", help="judge as of this date YYYY-MM-DD (default: today)")
    compliance.add_argument(
        "--within-days", type=int, default=30, help="insurance expiry warning horizon"
    )


def _register_visits(leaves: Any) -> None:
    visit = group(leaves, "visit", "pre-registration, check-in, and check-out")
    add = leaf(visit, "add", "pre-register a visitor", _visit_add)
    _add_visit_booking_arguments(add)
    add.add_argument(
        "--from", dest="expected_from", help="expected arrival, UTC ISO (default: now)"
    )
    add.add_argument(
        "--until", dest="expected_until", help="expected departure, UTC ISO (default: +12h)"
    )
    walk_in = leaf(leaves, "walk-in", "register and check in an unannounced visitor", _walk_in)
    _add_visit_booking_arguments(walk_in)
    walk_in.add_argument("--badge", required=True, help="badge number issued")
    walk_in.add_argument("--until", dest="expected_until", help="expected departure, UTC ISO")
    walk_in.add_argument("--at", help="check-in time, UTC ISO (default: now)")
    walk_in.add_argument(
        "--induction", action="store_true", help="induction acknowledged at the gate"
    )
    listing = leaf(
        visit,
        "list",
        "list visits",
        list_handler(
            visitors.list_visits,
            VISIT_COLUMNS,
            filters=(
                ("status", "status"),
                ("company_code", "company"),
                ("site_code", "site"),
                ("search", "search"),
                ("limit", "limit"),
            ),
        ),
    )
    listing.add_argument("--status", choices=VISIT_STATUSES)
    listing.add_argument("--company", help="only this company code")
    listing.add_argument("--site", help="only this site code")
    listing.add_argument("--search", help="match number, visitor, or host")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(visit, "show", "show one visit", _visit_show)
    show.add_argument("number")
    induction = leaf(visit, "induction", "record induction acknowledgement", _visit_induction)
    induction.add_argument("number")
    induction.add_argument("--at", help="acknowledgement time, UTC ISO (default: now)")
    check_in = leaf(visit, "check-in", "check a visitor in against a badge", _visit_check_in)
    check_in.add_argument("number")
    check_in.add_argument("--badge", required=True, help="badge number issued")
    check_in.add_argument("--at", help="check-in time, UTC ISO (default: now)")
    check_in.add_argument(
        "--induction", action="store_true", help="induction acknowledged at the gate"
    )
    check_out = leaf(visit, "check-out", "check a visitor out", _visit_check_out)
    check_out.add_argument("number")
    check_out.add_argument("--at", help="check-out time, UTC ISO (default: now)")
    for name, help_text, handler in (
        ("cancel", "cancel an expected visit", _visit_cancel),
        ("no-show", "mark an expected visit as a no-show", _visit_no_show),
    ):
        command = leaf(visit, name, help_text, handler)
        command.add_argument("number")
        command.add_argument("--reason", default="")


# Re-exported so existing imports keep working; register()/_register_visits()
# above resolve these handlers/columns at call time, after these imports run.
from frostline.visitors_cli_handlers import HISTORY_COLUMNS as HISTORY_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import ON_SITE_COLUMNS as ON_SITE_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import OVERSTAY_COLUMNS as OVERSTAY_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import VISIT_COLUMNS as VISIT_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _report_history as _report_history  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _report_on_site as _report_on_site  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _report_overstays as _report_overstays  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_add as _visit_add  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_cancel as _visit_cancel  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_check_in as _visit_check_in  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_check_out as _visit_check_out  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_induction as _visit_induction  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_no_show as _visit_no_show  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _visit_show as _visit_show  # noqa: E402, PLC0414
from frostline.visitors_cli_handlers import _walk_in as _walk_in  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import COMPANY_COLUMNS as COMPANY_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import COMPLIANCE_COLUMNS as COMPLIANCE_COLUMNS  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _company_add as _company_add  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _company_approve as _company_approve  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _company_insurance as _company_insurance  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _company_show as _company_show  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _company_suspend as _company_suspend  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _register_companies as _register_companies  # noqa: E402, PLC0414
from frostline.visitors_company_cli_register import _report_compliance as _report_compliance  # noqa: E402, PLC0414
