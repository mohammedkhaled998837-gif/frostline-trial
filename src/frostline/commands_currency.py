"""CLI group: currency (currencies, FX rates, card assignment, reports).

Examples:
    frostline currency add USD "US dollar" --base
    frostline currency add EUR "Euro"
    frostline currency fx add EUR USD 108 100 --valid-from 2026-01-01 \\
        --source "ECB reference"
    frostline currency rate-card assign 3 EUR
    frostline currency convert 12500 EUR USD --on-date 2026-01-15
    frostline currency report revaluation --as-of 2026-01-31

Amounts are integer minor units of their currency. An FX rate is an
exact rational converting major units: ``108 100`` means one euro is
1.08 dollars. A rate card with no assignment prices in the base
currency, exactly as cards did before currencies existed.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import currency
from frostline.command_common import emit_result, emit_rows, group, leaf

CURRENCY_COLUMNS = ["code", "name", "minor_units", "is_base", "status"]
FX_COLUMNS = [
    "id",
    "from_currency_code",
    "to_currency_code",
    "rate_numerator",
    "rate_denominator",
    "valid_from",
    "valid_to",
    "status",
    "source",
]


def _add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        currency.create_currency(
            args.conn,
            code=args.code,
            name=args.name,
            minor_units=args.minor_units,
            is_base=args.base,
            note=args.note,
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    rows = currency.list_currencies(args.conn, status=args.status)
    return emit_rows(args, rows, CURRENCY_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, currency.get_currency(args.conn, args.code))


def _retire(args: argparse.Namespace) -> int:
    return emit_result(args, currency.retire_currency(args.conn, args.code, actor=args.actor))


def _set_base(args: argparse.Namespace) -> int:
    return emit_result(args, currency.set_base_currency(args.conn, args.code, actor=args.actor))


def _fx_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        currency.create_fx_rate(
            args.conn,
            from_code=args.from_code,
            to_code=args.to_code,
            rate_numerator=args.rate_numerator,
            rate_denominator=args.rate_denominator,
            valid_from=args.valid_from,
            valid_to=args.valid_to or "",
            source=args.source,
            actor=args.actor,
        ),
    )


def _fx_list(args: argparse.Namespace) -> int:
    rows = currency.list_fx_rates(
        args.conn,
        from_code=args.from_code,
        to_code=args.to_code,
        status=args.status,
        on_date=args.on_date,
    )
    return emit_rows(args, rows, FX_COLUMNS)


def _fx_retire(args: argparse.Namespace) -> int:
    return emit_result(args, currency.retire_fx_rate(args.conn, args.rate_id, actor=args.actor))


def _rate_card_assign(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        currency.assign_rate_card_currency(
            args.conn,
            rate_card_id=args.rate_card_id,
            currency_code=args.currency_code,
            actor=args.actor,
        ),
    )


def _rate_card_show(args: argparse.Namespace) -> int:
    return emit_result(args, currency.rate_card_currency(args.conn, args.rate_card_id))


def _rate_card_clear(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        currency.clear_rate_card_currency(
            args.conn, rate_card_id=args.rate_card_id, actor=args.actor
        ),
    )


def register(subparsers: Any) -> None:
    """Register the ``currency`` command group."""
    leaves = group(subparsers, "currency", "currencies, FX rates, and revaluation")

    add = leaf(leaves, "add", "register a currency", _add)
    add.add_argument("code", help="three-letter ISO code, e.g. EUR")
    add.add_argument("name")
    add.add_argument(
        "--minor-units",
        type=int,
        required=True,
        help="minor-unit exponent for this currency, e.g. 2 for cents, 0 for yen (no default)",
    )
    add.add_argument("--base", action="store_true", help="designate the base currency")
    add.add_argument("--note", default="")
    listing = leaf(leaves, "list", "list currencies", _list)
    listing.add_argument("--status", choices=currency.CURRENCY_STATUSES)
    show = leaf(leaves, "show", "show one currency", _show)
    show.add_argument("code")
    retire = leaf(leaves, "retire", "retire a currency for new use", _retire)
    retire.add_argument("code")
    set_base = leaf(leaves, "set-base", "designate the base currency", _set_base)
    set_base.add_argument("code")

    fx = group(leaves, "fx", "exact FX rates")
    fx_add = leaf(fx, "add", "record an FX rate (numerator denominator)", _fx_add)
    fx_add.add_argument("from_code")
    fx_add.add_argument("to_code")
    fx_add.add_argument("rate_numerator", type=int)
    fx_add.add_argument("rate_denominator", type=int)
    fx_add.add_argument("--valid-from", required=True, help="first day, YYYY-MM-DD")
    fx_add.add_argument("--valid-to", help="last day, YYYY-MM-DD; omit for open-ended")
    fx_add.add_argument("--source", default="", help="where the rate came from")
    fx_list = leaf(fx, "list", "list FX rates", _fx_list)
    fx_list.add_argument("--from-code")
    fx_list.add_argument("--to-code")
    fx_list.add_argument("--status", choices=currency.CURRENCY_STATUSES)
    fx_list.add_argument("--on-date", help="only rates covering YYYY-MM-DD")
    fx_retire = leaf(fx, "retire", "retire an FX rate", _fx_retire)
    fx_retire.add_argument("rate_id", type=int)

    cards = group(leaves, "rate-card", "rate-card currency assignment")
    assign = leaf(cards, "assign", "price a rate card in a currency", _rate_card_assign)
    assign.add_argument("rate_card_id", type=int)
    assign.add_argument("currency_code")
    card_show = leaf(cards, "show", "show a rate card's currency", _rate_card_show)
    card_show.add_argument("rate_card_id", type=int)
    clear = leaf(cards, "clear", "return a rate card to base pricing", _rate_card_clear)
    clear.add_argument("rate_card_id", type=int)

    convert = leaf(leaves, "convert", "convert minor units at the FX rate", _convert)
    convert.add_argument("amount_cents", type=int, help="minor units of the from currency")
    convert.add_argument("from_code")
    convert.add_argument("to_code")
    convert.add_argument("--on-date", help="rate date, YYYY-MM-DD; default today")

    reports = group(leaves, "report", "currency reports")
    revaluation = leaf(
        reports, "revaluation", "restate open receivables at current FX", _report_revaluation
    )
    revaluation.add_argument("--as-of", help="rate date, YYYY-MM-DD; default today")
    leaf(reports, "exposure", "open receivables by currency", _report_exposure)


# Conversion and report handlers live in ``currency_cli_convert``
# (split for size); re-exported here so registration and callers
# see one commands_currency module.
from frostline.currency_cli_convert import (  # noqa: E402,F401
    EXPOSURE_COLUMNS,
    REVALUATION_COLUMNS,
    _convert,
    _report_exposure,
    _report_revaluation,
)
