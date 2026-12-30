"""CLI registration for visitor companies and their approval."""

from __future__ import annotations

from typing import Any

from frostline import visitors, visitors_reports
from frostline.command_common import group, leaf, list_handler, report_handler, result_handler
from frostline.visitors import COMPANY_KINDS, COMPANY_STATUSES

COMPANY_COLUMNS = ["code", "name", "kind", "status", "insurance_expiry", "contact_name"]
COMPLIANCE_COLUMNS = [
    "code",
    "name",
    "kind",
    "status",
    "insurance_expiry",
    "insurance_days_left",
    "can_check_in",
]


_company_add = result_handler(
    visitors.register_company,
    [
        ("code", "code"),
        ("name", "name"),
        ("kind", "kind"),
        ("insurance_expiry", "insurance_expiry"),
        ("insurance_reference", "insurance_ref"),
        ("contact_name", "contact_name"),
        ("contact_email", "contact_email"),
        ("contact_phone", "contact_phone"),
    ],
)
_company_show = result_handler(visitors.get_company, positional=("code",), actor=False)
_company_approve = result_handler(visitors.approve_company, positional=("code",))
_company_suspend = result_handler(visitors.suspend_company, positional=("code",))
_company_insurance = result_handler(
    visitors.renew_insurance,
    [("insurance_expiry", "expiry"), ("insurance_reference", "insurance_ref")],
    positional=("code",),
)
_report_compliance = report_handler(
    visitors_reports.compliance_report,
    COMPLIANCE_COLUMNS,
    rows_key="companies",
    filters=[("as_of", "as_of"), ("expiring_within_days", "within_days")],
)


def _register_companies(leaves: Any) -> None:
    company = group(leaves, "company", "outside companies and their approval")
    add = leaf(company, "add", "register a company (starts pending)", _company_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--kind", choices=COMPANY_KINDS, default="contractor")
    add.add_argument("--insurance-expiry", help="policy expiry date YYYY-MM-DD")
    add.add_argument("--insurance-ref", default="", help="policy reference")
    add.add_argument("--contact-name", default="")
    add.add_argument("--contact-email", default="")
    add.add_argument("--contact-phone", default="")
    listing = leaf(
        company,
        "list",
        "list companies",
        list_handler(
            visitors.list_companies,
            COMPANY_COLUMNS,
            filters=(
                ("status", "status"),
                ("kind", "kind"),
                ("search", "search"),
                ("limit", "limit"),
            ),
        ),
    )
    listing.add_argument("--status", choices=COMPANY_STATUSES)
    listing.add_argument("--kind", choices=COMPANY_KINDS)
    listing.add_argument("--search", help="match code or name")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(company, "show", "show one company", _company_show)
    show.add_argument("code")
    approve = leaf(company, "approve", "approve a company for site access", _company_approve)
    approve.add_argument("code")
    suspend = leaf(company, "suspend", "suspend a company; check-ins refused", _company_suspend)
    suspend.add_argument("code")
    insurance = leaf(company, "insurance", "record renewed insurance", _company_insurance)
    insurance.add_argument("code")
    insurance.add_argument("--expiry", required=True, help="new expiry date YYYY-MM-DD")
    insurance.add_argument("--insurance-ref", help="new policy reference")
