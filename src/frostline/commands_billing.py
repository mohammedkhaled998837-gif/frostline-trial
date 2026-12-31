"""CLI groups for billing: ``rate``, ``invoice``, and ``payment``.

Money arguments are typed the way operators write them (``12.50``)
and parsed to exact cents before reaching the services. Every leaf
accepts ``--json``; the human view shows the columns an operator
scans for, the JSON view carries the full record.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import billing, billing_invoices, billing_reports
from frostline.command_common import AGING_COLUMNS, emit_document, emit_result
from frostline.command_common import emit_rows as _emit_rows
from frostline.money import parse_cents
from frostline.render import emit, print_dict_table, print_table


def _emit_invoice(args: argparse.Namespace, invoice: dict[str, Any]) -> int:
    return emit_document(
        args,
        invoice,
        exclude=("lines", "payments"),
        sections=[
            (None, "lines", ["kind", "description", "qty_units", "unit_display", "amount_display"])
        ],
    )


def _invoice_generate(args: argparse.Namespace) -> int:
    invoice = billing_invoices.generate_invoice(
        args.conn,
        customer_code=args.customer,
        period_start=args.start,
        period_end=args.end,
        rate_card_id=args.rate_card,
        force=args.force,
        actor=args.actor,
    )
    return _emit_invoice(args, invoice)


def _invoice_preview(args: argparse.Namespace) -> int:
    preview = billing.preview_charges(
        args.conn,
        customer_code=args.customer,
        period_start=args.start,
        period_end=args.end,
        rate_card_id=args.rate_card,
    )
    return emit_document(
        args,
        preview,
        exclude=("lines", "lots"),
        sections=[
            (None, "lines", ["kind", "description", "qty_units", "unit_cents", "amount_cents"])
        ],
    )


def _invoice_list(args: argparse.Namespace) -> int:
    invoices = billing_invoices.list_invoices(
        args.conn,
        customer_code=args.customer,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    return _emit_rows(
        args,
        invoices,
        [
            "number",
            "customer_code",
            "status",
            "period_start",
            "period_end",
            "due_at",
            "total_display",
            "paid_display",
            "balance_display",
        ],
    )


def _invoice_show(args: argparse.Namespace) -> int:
    return _emit_invoice(args, billing_invoices.get_invoice(args.conn, args.number))


def _invoice_issue(args: argparse.Namespace) -> int:
    invoice = billing_invoices.issue_invoice(
        args.conn, args.number, issued_at=args.at, actor=args.actor
    )
    return _emit_invoice(args, invoice)


def _invoice_void(args: argparse.Namespace) -> int:
    invoice = billing_invoices.void_invoice(
        args.conn, args.number, voided_at=args.at, confirm=args.yes, actor=args.actor
    )
    return _emit_invoice(args, invoice)


def _invoice_adjust(args: argparse.Namespace) -> int:
    invoice = billing_invoices.add_adjustment(
        args.conn,
        args.number,
        amount_cents=parse_cents(args.amount, field="adjustment amount"),
        description=args.description,
        actor=args.actor,
        choice=args.choice,
    )
    return _emit_invoice(args, invoice)


def _invoice_overdue(args: argparse.Namespace) -> int:
    rows = billing_reports.overdue_invoices(args.conn, as_of=args.as_of)
    return _emit_rows(
        args,
        rows,
        ["number", "customer_code", "status", "due_at", "days_overdue", "balance_display"],
    )


def _invoice_overdue_sweep(args: argparse.Namespace) -> int:
    result = billing_reports.mark_overdue(args.conn, as_of=args.as_of, actor=args.actor)
    return emit_result(args, result)


def _invoice_balance(args: argparse.Namespace) -> int:
    if args.customer:
        return emit_result(args, billing_reports.customer_balance(args.conn, args.customer))
    return _emit_rows(
        args,
        billing_reports.balances(args.conn),
        [
            "customer_code",
            "open_invoices",
            "open_balance_display",
            "overdue_balance_display",
            "draft_total_display",
            "over_credit_limit",
        ],
    )


def _invoice_aging(args: argparse.Namespace) -> int:
    report = billing_reports.aging_report(args.conn, as_of=args.as_of)
    if args.json:
        emit(report, as_json=True)
        return 0
    columns = AGING_COLUMNS
    rows = [[row.get(c, "") for c in columns] for row in report["customers"]]
    totals = report["totals"]
    rows.append(
        [
            "TOTAL",
            totals["current"],
            totals["days_1_30"],
            totals["days_31_60"],
            totals["days_61_90"],
            totals["days_90_plus"],
            totals["total_display"],
        ]
    )
    print(f"Aging as of {report['as_of']} (bucket amounts in cents)")
    print_table(columns, rows)
    return 0


def _invoice_revenue(args: argparse.Namespace) -> int:
    summary = billing_reports.revenue_summary(
        args.conn, from_month=args.from_month, to_month=args.to_month
    )
    if args.json:
        emit(summary, as_json=True)
        return 0
    print_dict_table(["month", "kind", "qty_units", "amount_display"], summary["rows"])
    print(f"Total before tax: {summary['total_display']}  Tax: {summary['tax_display']}")
    return 0


def _payment_add(args: argparse.Namespace) -> int:
    payment = billing_invoices.record_payment(
        args.conn,
        args.number,
        amount_cents=parse_cents(args.amount, field="payment amount"),
        method=args.method,
        reference=args.reference,
        received_at=args.at,
        actor=args.actor,
    )
    return emit_result(args, payment)


def _payment_list(args: argparse.Namespace) -> int:
    payments = billing_invoices.list_payments(
        args.conn,
        invoice_number=args.invoice,
        customer_code=args.customer,
        limit=args.limit,
    )
    return _emit_rows(
        args,
        payments,
        [
            "id",
            "invoice_number",
            "customer_code",
            "amount_display",
            "method",
            "reference",
            "received_at",
        ],
    )


from frostline.billing_cli_rates import _rate_add as _rate_add  # noqa: E402, PLC0414
from frostline.billing_cli_rates import _rate_deactivate as _rate_deactivate  # noqa: E402, PLC0414
from frostline.billing_cli_rates import _rate_list as _rate_list  # noqa: E402, PLC0414
from frostline.billing_cli_rates import _rate_resolve as _rate_resolve  # noqa: E402, PLC0414
from frostline.billing_cli_rates import _rate_show as _rate_show  # noqa: E402, PLC0414
from frostline.billing_cli_register import (  # noqa: E402
    _register_invoice,
    _register_payment,
    _register_rate,
)


def register(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    _register_rate(subparsers)
    _register_invoice(subparsers)
    _register_payment(subparsers)
