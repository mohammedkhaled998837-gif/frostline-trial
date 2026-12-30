"""CLI registration for the onboarding group leaves.

Split from :mod:`frostline.commands_onboarding` (which owns the leaf
handlers) so each module stays reviewable. The compliance check and
report handlers live here with their registration.
"""

from __future__ import annotations

from typing import Any

from frostline import onboarding
from frostline.command_common import group, leaf, report_handler, result_handler
from frostline.commands_onboarding import (
    _case_add_doc,
    _case_approve,
    _case_list,
    _case_open,
    _case_record,
    _case_reinstate,
    _case_reject,
    _case_reject_doc,
    _case_review,
    _case_risk,
    _case_show,
    _case_submit,
    _case_suspend,
    _case_verify,
    _case_waive,
    _template_add,
    _template_list,
    _template_show,
    _template_status,
)

COMPLIANCE_COLUMNS = [
    "customer_code",
    "customer_status",
    "case_number",
    "case_status",
    "blocked",
    "next_review_at",
]
EXPIRY_COLUMNS = [
    "customer_code",
    "case_number",
    "item_code",
    "kind",
    "expires_at",
    "days_left",
    "expired",
]
REVIEW_COLUMNS = [
    "customer_code",
    "case_number",
    "case_status",
    "risk_rating",
    "next_review_at",
    "days_until_review",
    "overdue",
]


# -- compliance and reports --------------------------------------------


_check = result_handler(
    onboarding.customer_compliance,
    [("as_of", "as_of")],
    positional=("customer",),
    actor=False,
)
_report_compliance = report_handler(
    onboarding.compliance_report,
    COMPLIANCE_COLUMNS,
    rows_key="customers",
    filters=[("as_of", "as_of")],
)
_report_expiry = report_handler(
    onboarding.document_expiry_alerts,
    EXPIRY_COLUMNS,
    rows_key="alerts",
    filters=[("as_of", "as_of"), ("within_days", "within_days")],
)
_report_reviews = report_handler(
    onboarding.review_due_report,
    REVIEW_COLUMNS,
    rows_key="cases",
    filters=[("as_of", "as_of"), ("within_days", "within_days")],
)


def _register_templates(leaves: Any) -> None:
    sub = group(leaves, "template", "checklist templates")
    add = leaf(sub, "add", "create a checklist template", _template_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument(
        "--item",
        action="append",
        metavar="CODE:KIND[:required|optional][:expiry]",
        help="checklist item, repeatable",
    )
    add.add_argument("--review-days", type=int, default=365, help="periodic review interval")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list templates", _template_list)
    listing.add_argument("--status", choices=onboarding.TEMPLATE_STATUSES)
    listing.add_argument("--search")
    show = leaf(sub, "show", "show a template and its items", _template_show)
    show.add_argument("code")
    status = leaf(sub, "status", "retire or reactivate a template", _template_status)
    status.add_argument("code")
    status.add_argument("status", choices=onboarding.TEMPLATE_STATUSES)


def _register_cases(leaves: Any) -> None:
    sub = group(leaves, "case", "onboarding cases")
    open_leaf = leaf(sub, "open", "open a case for a customer", _case_open)
    open_leaf.add_argument("customer")
    open_leaf.add_argument("template")
    open_leaf.add_argument("--note", default="")
    show = leaf(sub, "show", "show a case and its documents", _case_show)
    show.add_argument("number")
    listing = leaf(sub, "list", "list cases", _case_list)
    listing.add_argument("--status", choices=onboarding.CASE_STATUSES)
    listing.add_argument("--customer")
    add_doc = leaf(sub, "add-doc", "add an ad-hoc document to a case", _case_add_doc)
    add_doc.add_argument("number")
    add_doc.add_argument("item_code")
    add_doc.add_argument("label")
    add_doc.add_argument("--kind", choices=onboarding.DOCUMENT_KINDS, default="other")
    add_doc.add_argument("--optional", action="store_true", help="not required for approval")
    add_doc.add_argument("--expiry", action="store_true", help="document carries an expiry date")
    record = leaf(sub, "record", "record a received document copy", _case_record)
    record.add_argument("number")
    record.add_argument("item_code")
    record.add_argument("--reference", default="")
    record.add_argument("--issued", help="issue date, YYYY-MM-DD")
    record.add_argument("--expires", help="expiry date, YYYY-MM-DD")
    record.add_argument("--note", default="")
    verify = leaf(sub, "verify", "verify a received document", _case_verify)
    verify.add_argument("number")
    verify.add_argument("item_code")
    verify.add_argument("--on", help="verification date, YYYY-MM-DD (default today)")
    reject_doc = leaf(sub, "reject-doc", "reject a document copy", _case_reject_doc)
    reject_doc.add_argument("number")
    reject_doc.add_argument("item_code")
    reject_doc.add_argument("--reason", required=True)
    waive = leaf(sub, "waive", "waive a document requirement", _case_waive)
    waive.add_argument("number")
    waive.add_argument("item_code")
    waive.add_argument("--reason", required=True)
    _register_case_workflow(sub)


def _register_case_workflow(sub: Any) -> None:
    risk = leaf(sub, "risk", "set the case risk rating", _case_risk)
    risk.add_argument("number")
    risk.add_argument("risk_rating", choices=onboarding.RISK_RATINGS)
    submit = leaf(sub, "submit", "submit a draft case for review", _case_submit)
    submit.add_argument("number")
    approve = leaf(sub, "approve", "approve an in-review case", _case_approve)
    approve.add_argument("number")
    approve.add_argument("--on", help="approval date, YYYY-MM-DD (default today)")
    reject = leaf(sub, "reject", "reject a draft or in-review case", _case_reject)
    reject.add_argument("number")
    reject.add_argument("--reason", required=True)
    suspend = leaf(sub, "suspend", "suspend an approved case", _case_suspend)
    suspend.add_argument("number")
    suspend.add_argument("--reason", required=True)
    reinstate = leaf(sub, "reinstate", "reinstate a suspended case", _case_reinstate)
    reinstate.add_argument("number")
    reinstate.add_argument("--on", help="reinstatement date, YYYY-MM-DD (default today)")
    review = leaf(sub, "review", "complete the periodic review", _case_review)
    review.add_argument("number")
    review.add_argument("--on", help="review date, YYYY-MM-DD (default today)")
