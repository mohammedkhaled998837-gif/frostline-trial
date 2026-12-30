"""Credit-note leaf handlers for the billing extras CLI groups.

Split from :mod:`frostline.commands_billing_extras` (which owns the
statement, dunning, and billing-run handlers and registration) so
each module stays reviewable. The handlers are re-exported from
``commands_billing_extras`` so existing imports are unchanged.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import billing_extras, billing_extras_apply
from frostline.command_scaffold import AGING_COLUMNS, emit_document, emit_result
from frostline.command_scaffold import emit_rows as _emit_rows
from frostline.errors import ValidationError
from frostline.money import parse_cents
from frostline.render import emit, print_dict_table


def _emit_note(args: argparse.Namespace, note: dict[str, Any]) -> int:
    return emit_document(
        args,
        note,
        exclude=("lines", "applications", "refunds"),
        sections=[
            ("Credited lines", "lines", ["invoice_line_id", "description", "amount_display"]),
            ("Applications", "applications", ["invoice_number", "amount_display", "applied_at"]),
            ("Refunds", "refunds", ["amount_display", "method", "reference", "refunded_at"]),
        ],
    )


def _parse_credit_lines(specs: list[str] | None) -> list[tuple[int, int]] | None:
    """Parse repeatable ``--line LINE_ID:AMOUNT`` options."""
    if not specs:
        return None
    parsed: list[tuple[int, int]] = []
    for spec in specs:
        line_text, separator, amount_text = spec.partition(":")
        if not separator or not line_text.strip().isdigit():
            raise ValidationError(
                f"--line must look like LINE_ID:AMOUNT (e.g. 12:25.00), got {spec!r}"
            )
        parsed.append((int(line_text), parse_cents(amount_text, field="credit line amount")))
    return parsed


def _credit_issue(args: argparse.Namespace) -> int:
    note = billing_extras.issue_credit_note(
        args.conn,
        args.invoice,
        reason=args.reason,
        amount_cents=(parse_cents(args.amount, field="credit amount") if args.amount else None),
        lines=_parse_credit_lines(args.line),
        issued_at=args.at,
        actor=args.actor,
    )
    return _emit_note(args, note)


def _credit_list(args: argparse.Namespace) -> int:
    notes = billing_extras.list_credit_notes(
        args.conn, customer_code=args.customer, status=args.status, limit=args.limit
    )
    return _emit_rows(
        args,
        notes,
        [
            "number",
            "customer_code",
            "invoice_number",
            "status",
            "amount_display",
            "applied_display",
            "refunded_display",
            "remaining_display",
            "issued_at",
        ],
    )


def _credit_show(args: argparse.Namespace) -> int:
    return _emit_note(args, billing_extras.get_credit_note(args.conn, args.number))


def _credit_apply(args: argparse.Namespace) -> int:
    note = billing_extras_apply.apply_credit(
        args.conn,
        args.number,
        args.invoice,
        amount_cents=(parse_cents(args.amount, field="credit amount") if args.amount else None),
        applied_at=args.at,
        actor=args.actor,
    )
    return _emit_note(args, note)


def _credit_refund(args: argparse.Namespace) -> int:
    note = billing_extras_apply.refund_credit(
        args.conn,
        args.number,
        amount_cents=(parse_cents(args.amount, field="refund amount") if args.amount else None),
        method=args.method,
        reference=args.reference,
        refunded_at=args.at,
        actor=args.actor,
    )
    return _emit_note(args, note)


def _credit_void(args: argparse.Namespace) -> int:
    return _emit_note(
        args,
        billing_extras_apply.void_credit_note(
            args.conn, args.number, voided_at=args.at, actor=args.actor
        ),
    )


def _credit_balance(args: argparse.Namespace) -> int:
    return emit_result(args, billing_extras_apply.customer_position(args.conn, args.customer))


def _credit_aging(args: argparse.Namespace) -> int:
    report = billing_extras_apply.aging_with_credit(args.conn, as_of=args.as_of)
    if args.json:
        emit(report, as_json=True)
        return 0
    columns = [*AGING_COLUMNS, "unapplied_credit_cents", "net_total_display"]
    print(f"Aging with credit as of {report['as_of']} (bucket amounts in cents)")  # noqa: T201
    print_dict_table(columns, report["customers"])
    return 0
