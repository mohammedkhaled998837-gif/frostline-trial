"""CLI groups for billing depth: ``credit``, ``statement``,
``dunning``, and ``billing`` (prorated pricing and the billing run).

Money arguments are typed the way operators write them (``12.50``)
and parsed to exact cents before reaching the services. Every leaf
accepts ``--json`` and ``--actor``.
"""

from __future__ import annotations

import argparse

from frostline import (
    billing_extras_dunning,
    billing_extras_runs,
    billing_extras_statements,
)
from frostline.command_common import emit_document, emit_result
from frostline.command_common import emit_rows as _emit_rows
from frostline.render import emit, print_dict_table, print_heading, print_record, print_table


def _statement_show(args: argparse.Namespace) -> int:
    statement = billing_extras_statements.customer_statement(
        args.conn, args.customer, period_start=args.start, period_end=args.end
    )
    if args.json:
        emit(statement, as_json=True)
    else:
        print(billing_extras_statements.render_statement_text(statement), end="")
    return 0


def _dunning_list(args: argparse.Namespace) -> int:
    report = billing_extras_dunning.dunning_list(
        args.conn,
        reminder_days=args.reminder_days,
        warning_days=args.warning_days,
        final_days=args.final_days,
        cooldown_days=args.cooldown,
        as_of=args.as_of,
        include_suppressed=args.include_suppressed,
    )
    if args.json:
        emit(report, as_json=True)
        return 0
    rows = [
        [
            entry["customer_code"],
            entry["level"],
            entry["max_days_overdue"],
            len(entry["invoices"]),
            entry["total_overdue_display"],
            entry["net_overdue_display"],
            "yes" if entry["suppressed"] else "no",
            entry["suggested_action"],
        ]
        for entry in report["customers"]
    ]
    print(
        f"Dunning as of {report['as_of']} "
        f"(reminder {report['reminder_days']}d, warning {report['warning_days']}d, "
        f"final {report['final_days']}d, cooldown {report['cooldown_days']}d; "
        f"{report['suppressed_count']} customer(s) in cooldown, hidden)"
    )
    print_table(
        ["customer", "level", "days", "invoices", "overdue", "net", "suppressed", "action"],
        rows,
    )
    return 0


def _dunning_record(args: argparse.Namespace) -> int:
    notice = billing_extras_dunning.record_dunning_notice(
        args.conn,
        args.customer,
        reminder_days=args.reminder_days,
        warning_days=args.warning_days,
        final_days=args.final_days,
        cooldown_days=args.cooldown,
        as_of=args.as_of,
        channel=args.channel,
        note=args.note,
        force=args.force,
        actor=args.actor,
    )
    return emit_result(args, notice)


def _dunning_history(args: argparse.Namespace) -> int:
    notices = billing_extras_dunning.dunning_history(
        args.conn, customer_code=args.customer, limit=args.limit
    )
    return _emit_rows(
        args,
        notices,
        ["id", "customer_code", "level", "total_overdue_display", "channel", "sent_at", "actor"],
    )


def _billing_prorate_preview(args: argparse.Namespace) -> int:
    preview = billing_extras_runs.preview_charges_prorated(
        args.conn, customer_code=args.customer, period_start=args.start, period_end=args.end
    )
    if args.json:
        emit(preview, as_json=True)
        return 0
    summary = {k: v for k, v in preview.items() if k not in ("lines", "segments")}
    print_record(summary)
    print_heading("Segments")
    print_dict_table(
        ["period_start", "period_end", "rate_card_name", "unit_days", "subtotal_cents"],
        preview["segments"],
    )
    if preview["lines"]:
        print_heading("Lines")
        print_dict_table(
            ["kind", "description", "qty_units", "unit_cents", "amount_cents"],
            preview["lines"],
        )
    return 0


def _billing_prorate_generate(args: argparse.Namespace) -> int:
    invoice = billing_extras_runs.generate_invoice_prorated(
        args.conn,
        customer_code=args.customer,
        period_start=args.start,
        period_end=args.end,
        force=args.force,
        actor=args.actor,
    )
    return emit_document(
        args,
        invoice,
        exclude=("lines", "payments", "segments"),
        sections=[
            (None, "lines", ["kind", "description", "qty_units", "unit_display", "amount_display"])
        ],
    )


def _billing_run(args: argparse.Namespace) -> int:
    result = billing_extras_runs.billing_run(
        args.conn,
        period_start=args.start,
        period_end=args.end,
        dry_run=args.dry_run,
        prorated=args.prorated,
        issue=args.issue,
        actor=args.actor,
    )
    if args.json:
        emit(result, as_json=True)
        return 0
    print(
        f"Billing run {result['period_start']} to {result['period_end']}"
        f"{' (dry run)' if result['dry_run'] else ''}: "
        f"{result['counts']}  total {result['generated_total_display']}"
    )
    print_dict_table(
        ["customer_code", "outcome", "invoice_number", "total_display", "detail"],
        result["outcomes"],
    )
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    _register_credit(subparsers)
    _register_statement(subparsers)
    _register_dunning(subparsers)
    _register_billing(subparsers)


# Credit-note handlers live in billing_extras_cli_credit (split for
# size) and are re-exported here; this import must precede the
# register import below, which reads the handlers from this module.
from frostline.billing_extras_cli_credit import _credit_aging as _credit_aging  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _credit_apply as _credit_apply  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import (  # noqa: E402
    _credit_balance as _credit_balance,  # noqa: PLC0414
)
from frostline.billing_extras_cli_credit import _credit_issue as _credit_issue  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _credit_list as _credit_list  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _credit_refund as _credit_refund  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _credit_show as _credit_show  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _credit_void as _credit_void  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import _emit_note as _emit_note  # noqa: E402, PLC0414
from frostline.billing_extras_cli_credit import (  # noqa: E402
    _parse_credit_lines as _parse_credit_lines,  # noqa: PLC0414
)
from frostline.billing_extras_cli_register import (  # noqa: E402
    _register_billing,
    _register_credit,
    _register_dunning,
    _register_statement,
)
