"""CLI registration for the billing group leaves.

Split from :mod:`frostline.commands_billing` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline.argsutil import add_pagination
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.commands_billing import (
    _invoice_adjust,
    _invoice_aging,
    _invoice_balance,
    _invoice_generate,
    _invoice_issue,
    _invoice_list,
    _invoice_overdue,
    _invoice_overdue_sweep,
    _invoice_preview,
    _invoice_revenue,
    _invoice_show,
    _invoice_void,
    _payment_add,
    _payment_list,
    _rate_add,
    _rate_deactivate,
    _rate_list,
    _rate_resolve,
    _rate_show,
)


def _register_rate(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    rate_sub = group(subparsers, "rate", "billing rate cards")

    add = _leaf(rate_sub, "add", "create a rate card", _rate_add)
    add.add_argument("--name", required=True, help="rate card name")
    add.add_argument("--customer", help="customer code; omit for the site default card")
    add.add_argument(
        "--from", dest="effective_from", required=True, help="first effective date, YYYY-MM-DD"
    )
    add.add_argument("--to", dest="effective_to", help="last effective date, YYYY-MM-DD")
    add.add_argument("--storage", default="0", help="storage price per unit-day, e.g. 0.12")
    add.add_argument("--receiving", default="0", help="receiving price per unit")
    add.add_argument("--picking", default="0", help="picking price per unit")
    add.add_argument("--shipping", default="0", help="shipping price per order")
    add.add_argument("--min-charge", default="0", help="minimum invoice charge")
    add.add_argument(
        "--tax-bps", type=int, default=0, help="tax rate in basis points (875 = 8.75%%)"
    )

    listing = _leaf(rate_sub, "list", "list rate cards", _rate_list)
    listing.add_argument("--customer", help="only this customer's cards")
    listing.add_argument("--default", action="store_true", help="only default cards")
    listing.add_argument("--active", action="store_true", help="only active cards")

    show = _leaf(rate_sub, "show", "show one rate card", _rate_show)
    show.add_argument("id", type=int, help="rate card id")

    deactivate = _leaf(rate_sub, "deactivate", "retire a rate card", _rate_deactivate)
    deactivate.add_argument("id", type=int, help="rate card id")

    resolve = _leaf(rate_sub, "resolve", "show the card pricing a customer", _rate_resolve)
    resolve.add_argument("customer", help="customer code")
    resolve.add_argument("--on", help="date to resolve for, YYYY-MM-DD (default today)")


def _register_invoice(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    invoice_sub = group(subparsers, "invoice", "invoices, balances, and revenue")

    generate = _leaf(
        invoice_sub, "generate", "build a draft invoice for a period", _invoice_generate
    )
    generate.add_argument("customer", help="customer code")
    generate.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    generate.add_argument("--end", required=True, help="period end, YYYY-MM-DD")
    generate.add_argument("--rate-card", type=int, help="price with this rate card id")
    generate.add_argument(
        "--force", action="store_true", help="bill even if the period overlaps an existing invoice"
    )

    preview = _leaf(invoice_sub, "preview", "price a period without invoicing", _invoice_preview)
    preview.add_argument("customer", help="customer code")
    preview.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    preview.add_argument("--end", required=True, help="period end, YYYY-MM-DD")
    preview.add_argument("--rate-card", type=int, help="price with this rate card id")

    listing = _leaf(invoice_sub, "list", "list invoices", _invoice_list)
    listing.add_argument("--customer", help="only this customer's invoices")
    listing.add_argument(
        "--status", choices=["draft", "issued", "paid", "overdue", "void"], help="only this status"
    )
    add_pagination(listing)

    show = _leaf(invoice_sub, "show", "show an invoice with its lines", _invoice_show)
    show.add_argument("number", help="invoice number, e.g. INV-2026-0001")

    issue = _leaf(invoice_sub, "issue", "issue a draft invoice", _invoice_issue)
    issue.add_argument("number", help="invoice number")
    issue.add_argument("--at", help="issue timestamp or date (default now)")

    void = _leaf(invoice_sub, "void", "void an unpaid invoice", _invoice_void)
    void.add_argument("number", help="invoice number")
    void.add_argument("--at", help="void timestamp or date (default now)")
    void.add_argument(
        "--yes",
        action="store_true",
        help="confirm recording the void in the closed month named by --at",
    )

    adjust = _leaf(invoice_sub, "adjust", "add an adjustment line to a draft", _invoice_adjust)
    adjust.add_argument("number", help="invoice number")
    adjust.add_argument("amount", help="adjustment amount, negative to credit, e.g. -12.50")
    adjust.add_argument("--description", required=True, help="why this adjustment exists")
    adjust.add_argument(
        "--choice",
        choices=["correction", "discount", "settlement"],
        help="on a draft at its minimum charge floor, a negative amount must say "
        "whether it corrects a service charge (floor still applies) or is a "
        "discount off the floored total; settlement corrects an invoice of another "
        "month, up or down, outside this month's floor",
    )

    overdue = _leaf(invoice_sub, "overdue", "list invoices past due", _invoice_overdue)
    overdue.add_argument("--as-of", help="date to judge against, YYYY-MM-DD")

    sweep = _leaf(
        invoice_sub, "overdue-sweep", "mark past-due invoices overdue", _invoice_overdue_sweep
    )
    sweep.add_argument("--as-of", help="date to judge against, YYYY-MM-DD")

    balance = _leaf(invoice_sub, "balance", "customer balances", _invoice_balance)
    balance.add_argument("customer", nargs="?", help="customer code; omit for all")

    aging = _leaf(invoice_sub, "aging", "aging report for open balances", _invoice_aging)
    aging.add_argument("--as-of", help="date to judge against, YYYY-MM-DD")

    revenue = _leaf(invoice_sub, "revenue", "issued revenue by month and kind", _invoice_revenue)
    revenue.add_argument("--from-month", help="first month, YYYY-MM")
    revenue.add_argument("--to-month", help="last month, YYYY-MM")


def _register_payment(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    payment_sub = group(subparsers, "payment", "payments against invoices")

    pay = _leaf(payment_sub, "add", "record a payment", _payment_add)
    pay.add_argument("number", help="invoice number")
    pay.add_argument("amount", help="payment amount, e.g. 125.00")
    pay.add_argument(
        "--method",
        default="bank",
        choices=["bank", "card", "cash", "check", "credit"],
        help="payment method",
    )
    pay.add_argument("--reference", default="", help="bank reference or cheque number")
    pay.add_argument("--at", help="received timestamp or date (default now)")

    listing = _leaf(payment_sub, "list", "list payments", _payment_list)
    listing.add_argument("--invoice", help="only this invoice number")
    listing.add_argument("--customer", help="only this customer's payments")
    listing.add_argument("--limit", type=int, default=100, help="maximum rows")
