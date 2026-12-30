"""CLI group: onboarding (customer compliance cases and documents).

Examples:
    frostline onboarding template add STANDARD "Standard customer" \\
        --item TRADE-LICENCE:licence:required:expiry \\
        --item INSURANCE:insurance:required:expiry \\
        --item FOOD-SAFETY:food_safety:required:expiry \\
        --item TAX-ID:tax_id:required
    frostline onboarding case open ACME STANDARD
    frostline onboarding case record ONB-2026-0001 INSURANCE \\
        --reference POL-88 --issued 2026-01-01 --expires 2027-01-01
    frostline onboarding case verify ONB-2026-0001 INSURANCE
    frostline onboarding case submit ONB-2026-0001
    frostline onboarding case risk ONB-2026-0001 low
    frostline onboarding case approve ONB-2026-0001
    frostline onboarding check ACME
    frostline onboarding report compliance
    frostline onboarding report expiry --within-days 60
    frostline onboarding report reviews

Template item specs are ``CODE:KIND[:required|optional][:expiry]``;
the label is derived from the code. Document kinds: licence,
insurance, food_safety, tax_id, other. Onboarding surfaces a
blocked flag per customer; it never refuses an order by itself.
"""

from __future__ import annotations

from typing import Any

from frostline import onboarding
from frostline.command_common import document_handler, group, leaf, list_handler
from frostline.onboarding_cli_helpers import DOCUMENT_COLUMNS, ITEM_COLUMNS

TEMPLATE_COLUMNS = ["code", "name", "status", "review_interval_days", "item_count"]
CASE_COLUMNS = [
    "number",
    "customer_code",
    "template_code",
    "status",
    "risk_rating",
    "next_review_at",
]


def _case_document(service_fn: Any, fields: Any = (), **kwargs: Any) -> Any:
    """Document handler for a case record with its documents."""
    return document_handler(
        service_fn,
        fields,
        exclude=("documents",),
        sections=(("Documents", "documents", DOCUMENT_COLUMNS),),
        **kwargs,
    )


def _template_document(service_fn: Any, fields: Any = (), **kwargs: Any) -> Any:
    """Document handler for a template record with its items."""
    return document_handler(
        service_fn,
        fields,
        exclude=("items",),
        sections=(("Items", "items", ITEM_COLUMNS),),
        **kwargs,
    )


# -- templates ---------------------------------------------------------


_template_list = list_handler(
    onboarding.list_templates, TEMPLATE_COLUMNS, [("status", "status"), ("search", "search")]
)
_template_show = _template_document(onboarding.get_template, positional=("code",))
_template_status = _template_document(
    onboarding.set_template_status,
    [("status", "status")],
    positional=("code",),
    actor=True,
)


# -- cases -------------------------------------------------------------


_case_open = _case_document(
    onboarding.open_case,
    [("customer_code", "customer"), ("template_code", "template"), ("note", "note")],
    actor=True,
)
_case_show = _case_document(onboarding.get_case, positional=("number",))
_case_list = list_handler(
    onboarding.list_cases,
    CASE_COLUMNS,
    [("status", "status"), ("customer_code", "customer")],
)


_case_record = _case_document(
    onboarding.record_document,
    [
        ("reference", "reference"),
        ("issued_at", "issued"),
        ("expires_at", "expires"),
        ("note", "note"),
    ],
    positional=("number", "item_code"),
    actor=True,
)
_case_verify = _case_document(
    onboarding.verify_document,
    [("on_date", "on")],
    positional=("number", "item_code"),
    actor=True,
)
_case_reject_doc = _case_document(
    onboarding.reject_document,
    [("reason", "reason")],
    positional=("number", "item_code"),
    actor=True,
)
_case_waive = _case_document(
    onboarding.waive_document,
    [("reason", "reason")],
    positional=("number", "item_code"),
    actor=True,
)
_case_risk = _case_document(
    onboarding.set_risk_rating,
    [("risk_rating", "risk_rating")],
    positional=("number",),
    actor=True,
)
_case_submit = _case_document(onboarding.submit_case, positional=("number",), actor=True)
_case_approve = _case_document(
    onboarding.approve_case, [("on_date", "on")], positional=("number",), actor=True
)
_case_reject = _case_document(
    onboarding.reject_case, [("reason", "reason")], positional=("number",), actor=True
)
_case_suspend = _case_document(
    onboarding.suspend_case, [("reason", "reason")], positional=("number",), actor=True
)
_case_reinstate = _case_document(
    onboarding.reinstate_case, [("on_date", "on")], positional=("number",), actor=True
)
_case_review = _case_document(
    onboarding.complete_review, [("on_date", "on")], positional=("number",), actor=True
)


# -- registration ------------------------------------------------------

# The item-spec parser, case emitter, and add handlers live in
# ``onboarding_cli_helpers`` (split for size); re-exported here so
# callers see one onboarding command module. This import must come
# before the registration import below, which reads the add
# handlers from this module.
from frostline.onboarding_cli_helpers import _case_add_doc as _case_add_doc  # noqa: E402, PLC0414
from frostline.onboarding_cli_helpers import _emit_case as _emit_case  # noqa: E402, PLC0414
from frostline.onboarding_cli_helpers import _parse_item as _parse_item  # noqa: E402, PLC0414
from frostline.onboarding_cli_helpers import _template_add as _template_add  # noqa: E402, PLC0414
from frostline.onboarding_cli_register import (  # noqa: E402
    COMPLIANCE_COLUMNS,  # noqa: F401
    EXPIRY_COLUMNS,  # noqa: F401
    REVIEW_COLUMNS,  # noqa: F401
    _check,
    _register_case_workflow,  # noqa: F401
    _register_cases,
    _register_templates,
    _report_compliance,
    _report_expiry,
    _report_reviews,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "onboarding", "customer compliance cases and documents")
    _register_templates(leaves)
    _register_cases(leaves)
    check = leaf(leaves, "check", "one customer's compliance flag", _check)
    check.add_argument("customer")
    check.add_argument("--as-of", help="flag date, YYYY-MM-DD (default today)")
    report = group(leaves, "report", "compliance, expiry, and review reports")
    compliance = leaf(report, "compliance", "blocked flag per customer", _report_compliance)
    compliance.add_argument("--as-of", help="report date, YYYY-MM-DD (default today)")
    expiry = leaf(report, "expiry", "documents expired or expiring soon", _report_expiry)
    expiry.add_argument("--as-of", help="report date, YYYY-MM-DD (default today)")
    expiry.add_argument("--within-days", type=int, default=30)
    reviews = leaf(report, "reviews", "periodic reviews due soon", _report_reviews)
    reviews.add_argument("--as-of", help="report date, YYYY-MM-DD (default today)")
    reviews.add_argument("--within-days", type=int, default=30)
