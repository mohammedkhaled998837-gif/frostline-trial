"""CLI group: portal statement packs.

The ``portal`` group is shared with the SLA bundle commands in
``commands_sla`` (``portal export`` / ``portal verify``); whichever
module registers first creates the group and the other adds its
leaves to it, via :func:`portal_group`.

Examples:
    frostline portal pack ACME ./pack-acme --month 2026-11
    frostline portal pack ACME ./pack-acme \\
        --from 2026-11-01 --to 2026-11-30 --overwrite
    frostline portal verify-pack ./pack-acme
    frostline portal summary ACME --month 2026-11
    frostline portal packs --customer ACME
    frostline portal show-pack PACK-2026-0001
    frostline portal coverage --month 2026-11

With no period options the previous calendar month is used, which
is the pack month-end actually sends.
"""

from __future__ import annotations

import argparse
import calendar
from datetime import date
from typing import Any

from frostline import portal, portal_reports
from frostline.command_common import (
    emit_document,
    emit_files_document,
    emit_result,
    emit_rows,
    group,
    leaf,
)
from frostline.errors import ValidationError
from frostline.timeutil import format_date, today_utc


def portal_group(subparsers: Any) -> Any:
    """Return the shared ``portal`` subparsers, creating it if needed."""
    existing = subparsers.choices.get("portal")
    if existing is not None:
        for action in existing._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action
    return group(subparsers, "portal", "customer portal bundles and statement packs")


def _add_period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--month", help="calendar month YYYY-MM")
    parser.add_argument("--from", dest="from_date", help="period start YYYY-MM-DD")
    parser.add_argument("--to", help="period end YYYY-MM-DD")


def _period(args: argparse.Namespace) -> tuple[str, str]:
    if args.month:
        if args.from_date or args.to:
            raise ValidationError("pass either --month or --from/--to, not both")
        return portal.month_window(args.month)
    if args.from_date or args.to:
        if not (args.from_date and args.to):
            raise ValidationError("pass both --from and --to, or use --month")
        return args.from_date, args.to
    today = today_utc()
    year, month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    last_day = calendar.monthrange(year, month)[1]
    return format_date(date(year, month, 1)), format_date(date(year, month, last_day))


def _pack(args: argparse.Namespace) -> int:
    start, end = _period(args)
    result = portal.export_statement_pack(
        args.conn,
        args.customer,
        args.directory,
        period_start=start,
        period_end=end,
        overwrite=args.overwrite,
        actor=args.actor,
    )
    return emit_files_document(args, result)


def _verify_pack(args: argparse.Namespace) -> int:
    result = portal.verify_statement_pack(args.directory)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def _summary(args: argparse.Namespace) -> int:
    start, end = _period(args)
    result = portal_reports.customer_summary(
        args.conn, args.customer, period_start=start, period_end=end
    )
    return emit_document(args, result)


def _packs(args: argparse.Namespace) -> int:
    rows = portal.list_statement_packs(
        args.conn, customer_code=args.customer, limit=args.limit, offset=args.offset
    )
    return emit_rows(
        args,
        rows,
        [
            "number",
            "customer_code",
            "period_start",
            "period_end",
            "closing_balance_cents",
            "net_owed_cents",
            "directory",
        ],
    )


def _show_pack(args: argparse.Namespace) -> int:
    return emit_result(args, portal.get_statement_pack(args.conn, args.number))


def _coverage(args: argparse.Namespace) -> int:
    start, end = _period(args)
    report = portal_reports.pack_coverage(args.conn, period_start=start, period_end=end)
    if args.json:
        return emit_result(args, report)
    return emit_rows(
        args,
        report["customers"],
        [
            "customer_code",
            "has_pack",
            "pack_count",
            "latest_pack_number",
            "net_owed_cents",
            "generated_at",
        ],
    )


def register(subparsers: Any) -> None:
    leaves = portal_group(subparsers)
    pack = leaf(leaves, "pack", "export a monthly statement pack", _pack)
    pack.add_argument("customer")
    pack.add_argument("directory")
    _add_period(pack)
    pack.add_argument("--overwrite", action="store_true")
    verify = leaf(leaves, "verify-pack", "verify a statement pack", _verify_pack)
    verify.add_argument("directory")
    summary = leaf(leaves, "summary", "customer period summary", _summary)
    summary.add_argument("customer")
    _add_period(summary)
    packs = leaf(leaves, "packs", "list registered statement packs", _packs)
    packs.add_argument("--customer")
    packs.add_argument("--limit", type=int, default=200)
    packs.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show-pack", "show one registered statement pack", _show_pack)
    show.add_argument("number")
    coverage = leaf(leaves, "coverage", "statement-pack coverage by customer", _coverage)
    _add_period(coverage)
