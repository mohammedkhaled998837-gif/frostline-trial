"""CLI registration for the billing extras group leaves.

Split from :mod:`frostline.commands_billing_extras` (which owns the
leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline.argsutil import add_pagination
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.commands_billing_extras import (
    _billing_prorate_generate,
    _billing_prorate_preview,
    _billing_run,
    _credit_aging,
    _credit_apply,
    _credit_balance,
    _credit_issue,
    _credit_list,
    _credit_refund,
    _credit_show,
    _credit_void,
    _dunning_history,
    _dunning_list,
    _dunning_record,
    _statement_show,
)


def _register_credit(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    credit_sub = group(subparsers, "credit", "credit notes against invoices")

    issue = _leaf(credit_sub, "issue", "issue a credit note against an invoice", _credit_issue)
    issue.add_argument("invoice", help="source invoice number, e.g. INV-2026-0001")
    issue.add_argument("--amount", help="credit amount, e.g. 25.00 (or use --line)")
    issue.add_argument(
        "--line",
        action="append",
        metavar="LINE_ID:AMOUNT",
        help="credit a specific invoice line; repeatable",
    )
    issue.add_argument("--reason", required=True, help="why this credit is being given")
    issue.add_argument("--at", help="issue timestamp or date (default now)")

    listing = _leaf(credit_sub, "list", "list credit notes", _credit_list)
    listing.add_argument("--customer", help="only this customer's credit notes")
    listing.add_argument(
        "--status",
        choices=["open", "partially_applied", "applied", "refunded", "void"],
        help="only this status",
    )
    add_pagination(listing)

    show = _leaf(credit_sub, "show", "show a credit note in full", _credit_show)
    show.add_argument("number", help="credit note number, e.g. CN-2026-0001")

    apply = _leaf(credit_sub, "apply", "apply credit to an open invoice", _credit_apply)
    apply.add_argument("number", help="credit note number")
    apply.add_argument("invoice", help="invoice number to credit")
    apply.add_argument("--amount", help="amount to apply (default: as much as possible)")
    apply.add_argument("--at", help="applied timestamp or date (default now)")

    refund = _leaf(credit_sub, "refund", "refund unapplied credit in cash", _credit_refund)
    refund.add_argument("number", help="credit note number")
    refund.add_argument("--amount", help="amount to refund (default: all remaining)")
    refund.add_argument(
        "--method",
        default="bank",
        choices=["bank", "card", "cash", "check"],
        help="refund method",
    )
    refund.add_argument("--reference", default="", help="bank reference")
    refund.add_argument("--at", help="refunded timestamp or date (default now)")

    void = _leaf(credit_sub, "void", "void an untouched credit note", _credit_void)
    void.add_argument("number", help="credit note number")
    void.add_argument("--at", help="void timestamp or date (default now)")

    balance = _leaf(
        credit_sub, "balance", "customer position including unapplied credit", _credit_balance
    )
    balance.add_argument("customer", help="customer code")

    aging = _leaf(credit_sub, "aging", "aging report net of unapplied credit", _credit_aging)
    aging.add_argument("--as-of", help="date to judge against, YYYY-MM-DD")


def _register_statement(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    statement_sub = group(subparsers, "statement", "customer statements")

    show = _leaf(statement_sub, "show", "period statement for a customer", _statement_show)
    show.add_argument("customer", help="customer code")
    show.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    show.add_argument("--end", required=True, help="period end, YYYY-MM-DD")


def _add_dunning_policy(parser: argparse.ArgumentParser) -> None:
    """The site's collections policy; every value is required.

    There are no built-in defaults: the operator states the site's
    own reminder/warning/final thresholds and notice cooldown.
    """
    parser.add_argument(
        "--reminder-days",
        type=int,
        required=True,
        help="days overdue before a reminder, per the site collections policy (no default)",
    )
    parser.add_argument(
        "--warning-days",
        type=int,
        required=True,
        help="days overdue before a warning, per the site collections policy (no default)",
    )
    parser.add_argument(
        "--final-days",
        type=int,
        required=True,
        help="days overdue before a final notice, per the site collections policy (no default)",
    )
    parser.add_argument(
        "--cooldown",
        type=int,
        required=True,
        help="notice cooldown in days, per the site collections policy (no default)",
    )


def _register_dunning(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    dunning_sub = group(subparsers, "dunning", "overdue escalation and notices")

    listing = _leaf(dunning_sub, "list", "who needs chasing today", _dunning_list)
    listing.add_argument("--as-of", help="date to judge against, YYYY-MM-DD")
    _add_dunning_policy(listing)
    listing.add_argument(
        "--include-suppressed", action="store_true", help="also show customers in cooldown"
    )

    record = _leaf(dunning_sub, "record", "record a notice as sent", _dunning_record)
    record.add_argument("customer", help="customer code")
    record.add_argument("--as-of", help="date the notice is sent, YYYY-MM-DD")
    record.add_argument("--channel", default="email", help="how it was sent")
    record.add_argument("--note", default="", help="operator note")
    _add_dunning_policy(record)
    record.add_argument("--force", action="store_true", help="send inside the cooldown anyway")

    history = _leaf(dunning_sub, "history", "past dunning notices", _dunning_history)
    history.add_argument("--customer", help="only this customer's notices")
    history.add_argument("--limit", type=int, default=100, help="maximum rows")


def _register_billing(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    billing_sub = group(subparsers, "billing", "prorated pricing and the recurring billing run")

    preview = _leaf(
        billing_sub,
        "prorate-preview",
        "price a period across rate-card changes",
        _billing_prorate_preview,
    )
    preview.add_argument("customer", help="customer code")
    preview.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    preview.add_argument("--end", required=True, help="period end, YYYY-MM-DD")

    generate = _leaf(
        billing_sub,
        "prorate-generate",
        "draft an invoice priced across rate-card changes",
        _billing_prorate_generate,
    )
    generate.add_argument("customer", help="customer code")
    generate.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    generate.add_argument("--end", required=True, help="period end, YYYY-MM-DD")
    generate.add_argument(
        "--force", action="store_true", help="bill even if the period overlaps an existing invoice"
    )

    run = _leaf(billing_sub, "run", "invoice every active customer for a period", _billing_run)
    run.add_argument("--start", required=True, help="period start, YYYY-MM-DD")
    run.add_argument("--end", required=True, help="period end, YYYY-MM-DD")
    run.add_argument("--dry-run", action="store_true", help="report outcomes without invoicing")
    run.add_argument(
        "--prorated", action="store_true", help="price across mid-period rate-card changes"
    )
    run.add_argument("--issue", action="store_true", help="issue generated invoices immediately")
