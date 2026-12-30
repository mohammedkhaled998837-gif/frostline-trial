"""CLI leaf handlers for currency conversion and reports.

Split from :mod:`frostline.commands_currency` (which owns the other
currency leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import currency, currency_reports
from frostline.command_scaffold import emit_document, emit_result
from frostline.errors import StateError
from frostline.money import format_money
from frostline.timeutil import parse_date, today_utc

REVALUATION_COLUMNS = [
    "invoice_number",
    "customer_code",
    "currency_code",
    "outstanding_display",
    "outstanding_base_snapshot_cents",
    "outstanding_base_current_cents",
    "gain_loss_base_cents",
    "fx_missing",
]
EXPOSURE_COLUMNS = [
    "currency_code",
    "base_currency_code",
    "invoices",
    "outstanding_display",
]


def _convert(args: argparse.Namespace) -> int:
    day = parse_date(args.on_date, field="on date") if args.on_date else today_utc()
    from_currency = currency.get_currency(args.conn, args.from_code)
    to_currency = currency.get_currency(args.conn, args.to_code)
    rate = currency.resolve_fx(
        args.conn,
        from_code=str(from_currency["code"]),
        to_code=str(to_currency["code"]),
        on_date=day,
    )
    if rate is None:
        raise StateError(
            f"no active FX rate {from_currency['code']}->{to_currency['code']} "
            f"covers {day}; record one first"
        )
    converted = currency.convert_minor(
        args.amount_cents,
        rate_numerator=rate[0],
        rate_denominator=rate[1],
        from_minor_units=int(from_currency["minor_units"]),
        to_minor_units=int(to_currency["minor_units"]),
    )
    return emit_result(
        args,
        {
            "amount_cents": args.amount_cents,
            "from_currency_code": from_currency["code"],
            "amount_display": format_money(args.amount_cents, str(from_currency["code"])),
            "to_currency_code": to_currency["code"],
            "converted_cents": converted,
            "converted_display": format_money(converted, str(to_currency["code"])),
            "rate_numerator": rate[0],
            "rate_denominator": rate[1],
            "on_date": day.isoformat(),
        },
    )


def _report_revaluation(args: argparse.Namespace) -> int:
    report = currency_reports.revaluation_report(args.conn, as_of=args.as_of)
    return emit_document(
        args,
        report,
        exclude=("rows",),
        sections=(("Open non-base receivables", "rows", REVALUATION_COLUMNS),),
    )


def _report_exposure(args: argparse.Namespace) -> int:
    report = currency_reports.exposure_report(args.conn)
    return emit_document(
        args,
        report,
        exclude=("rows",),
        sections=(("Open receivables by currency", "rows", EXPOSURE_COLUMNS),),
    )
