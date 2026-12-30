"""CLI group: FX reference-rate history.

Examples:
    frostline fx-history record EUR USD 2026-12-24 1.0850 --source ECB
    frostline fx-history list --base EUR --quote USD
    frostline fx-history show EUR USD 2026-12-24
    frostline fx-history pairs
    frostline fx-history correct EUR USD 2026-12-24 --rate 1.0860 --source ECB
    frostline fx-history delete EUR USD 2026-12-24
    frostline fx-history lookup EUR USD 2026-12-27
    frostline fx-history convert 1250.00 EUR USD 2026-12-27 --places 2

A rate reads base-to-quote: ``EUR USD 1.0850`` means one euro
bought 1.0850 dollars on that date. Lookup is nearest-prior, so a
weekend date resolves to the last publication day; a future rate is
never used for a past date.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import fxhistory
from frostline.command_common import emit_result, emit_rows, group, leaf

_RATE_COLUMNS = ["pair", "date", "rate", "source", "note"]
_PAIR_COLUMNS = ["pair", "rates", "first_date", "last_date", "latest_rate", "latest_source"]


def _record(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        fxhistory.record_rate(
            args.conn,
            args.base,
            args.quote,
            args.date,
            args.rate,
            source=args.source or "",
            note=args.note or "",
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        fxhistory.list_rates(
            args.conn,
            base_currency=args.base,
            quote_currency=args.quote,
            source=args.source,
            date_from=args.date_from,
            date_to=args.date_to,
            limit=args.limit,
            offset=args.offset,
        ),
        _RATE_COLUMNS,
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, fxhistory.get_rate(args.conn, args.base, args.quote, args.date))


def _pairs(args: argparse.Namespace) -> int:
    return emit_rows(args, fxhistory.list_pairs(args.conn), _PAIR_COLUMNS)


def _correct(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        fxhistory.correct_rate(
            args.conn,
            args.base,
            args.quote,
            args.date,
            rate=args.rate,
            source=args.source,
            note=args.note,
            actor=args.actor,
        ),
    )


def _delete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        fxhistory.delete_rate(args.conn, args.base, args.quote, args.date, actor=args.actor),
    )


def _lookup(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        fxhistory.lookup_rate(
            args.conn, args.base, args.quote, args.date, max_age_days=args.max_age_days
        ),
    )


def _convert(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        fxhistory.convert_amount(
            args.conn,
            args.amount,
            args.base,
            args.quote,
            args.date,
            places=args.places,
            max_age_days=args.max_age_days,
        ),
    )


def _add_pair(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("base", help="base currency ISO code, e.g. EUR")
    parser.add_argument("quote", help="quote currency ISO code, e.g. USD")
    parser.add_argument("date", help="rate date YYYY-MM-DD")


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "fx-history", "FX reference-rate history")
    record = leaf(leaves, "record", "record one published reference rate", _record)
    _add_pair(record)
    record.add_argument("rate", help="exact decimal rate, e.g. 1.0850")
    record.add_argument("--source", help="where the figure came from, e.g. ECB")
    record.add_argument("--note", help="free-text note")
    list_leaf = leaf(leaves, "list", "list recorded rates, newest first per pair", _list)
    list_leaf.add_argument("--base", help="only this base currency")
    list_leaf.add_argument("--quote", help="only this quote currency")
    list_leaf.add_argument("--source", help="only rates from this source")
    list_leaf.add_argument("--from", dest="date_from", help="first rate date YYYY-MM-DD")
    list_leaf.add_argument("--to", dest="date_to", help="last rate date YYYY-MM-DD")
    list_leaf.add_argument("--limit", type=int, default=500)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show the rate recorded for one pair and date", _show)
    _add_pair(show)
    leaf(leaves, "pairs", "recorded pairs with span and latest rate", _pairs)
    correct = leaf(leaves, "correct", "correct a recorded rate in place", _correct)
    _add_pair(correct)
    correct.add_argument("--rate", help="corrected exact decimal rate")
    correct.add_argument("--source", help="corrected source")
    correct.add_argument("--note", help="replace the note")
    delete = leaf(leaves, "delete", "delete one recorded rate", _delete)
    _add_pair(delete)
    lookup = leaf(leaves, "lookup", "rate in force on a date (nearest prior)", _lookup)
    _add_pair(lookup)
    lookup.add_argument("--max-age-days", type=int, help="refuse a rate older than this many days")
    convert = leaf(leaves, "convert", "convert an amount at the rate in force", _convert)
    convert.add_argument("amount", help="exact decimal amount in base currency")
    _add_pair(convert)
    convert.add_argument("--places", type=int, default=2, help="result decimal places (0-12)")
    convert.add_argument("--max-age-days", type=int, help="refuse a rate older than this many days")
