"""CLI group: holiday calendar and business days.

Examples:
    frostline holidays create 2026-12-25 "Christmas Day" --recurring
    frostline holidays create 2026-08-15 "Summer shutdown" --site NORTH
    frostline holidays list --year 2027 --site NORTH
    frostline holidays show 2026-12-25 "Christmas Day"
    frostline holidays update 2026-12-25 "Christmas Day" --once
    frostline holidays delete 2026-08-15 "Summer shutdown" --site NORTH
    frostline holidays check 2026-12-25 --site NORTH
    frostline holidays add 2026-12-24 3 --site NORTH
    frostline holidays count 2026-12-01 2026-12-31
    frostline holidays next 2026-12-24

A holiday with no ``--site`` is global and closes every site; a
site holiday closes only that site. ``check`` exits 0 on a business
day and 1 on a weekend or holiday, so scripts can gate work on it.
The weekend is Saturday/Sunday only as a named assumption, echoed
as ``weekend_pattern``; a site on another weekend states it with
``--weekend-days fri,sat`` (or ``none`` for a seven-day site).
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import holidays
from frostline.command_common import emit_result, emit_rows, group, leaf

_HOLIDAY_COLUMNS = ["date", "name", "site_code", "recurring", "note"]


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        holidays.create_holiday(
            args.conn,
            args.date,
            args.name,
            site_code=args.site,
            recurring=args.recurring,
            note=args.note or "",
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        holidays.list_holidays(
            args.conn,
            year=args.year,
            site_code=args.site,
            limit=args.limit,
            offset=args.offset,
        ),
        _HOLIDAY_COLUMNS,
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(
        args, holidays.get_holiday(args.conn, args.date, args.name, site_code=args.site)
    )


def _update(args: argparse.Namespace) -> int:
    recurring = True if args.recurring else False if args.once else None
    kwargs: dict[str, Any] = {}
    if args.new_site is not None or args.global_calendar:
        kwargs["new_site_code"] = None if args.global_calendar else args.new_site
    return emit_result(
        args,
        holidays.update_holiday(
            args.conn,
            args.date,
            args.name,
            site_code=args.site,
            new_date=args.new_date,
            new_name=args.new_name,
            recurring=recurring,
            note=args.note,
            actor=args.actor,
            **kwargs,
        ),
    )


def _delete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        holidays.delete_holiday(
            args.conn, args.date, args.name, site_code=args.site, actor=args.actor
        ),
    )


def _check(args: argparse.Namespace) -> int:
    result = holidays.is_business_day(
        args.conn, args.date, site_code=args.site, weekend_days=args.weekend_days
    )
    emit_result(args, result)
    return 0 if result["is_business_day"] else 1


def _add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        holidays.add_business_days(
            args.conn, args.date, args.days, site_code=args.site, weekend_days=args.weekend_days
        ),
    )


def _count(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        holidays.business_day_count(
            args.conn,
            args.period_start,
            args.period_end,
            site_code=args.site,
            weekend_days=args.weekend_days,
        ),
    )


def _next(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        holidays.next_business_day(
            args.conn,
            args.date,
            site_code=args.site,
            weekend_days=args.weekend_days,
            inclusive=args.inclusive,
        ),
    )


def _add_identity(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("date", help="stored holiday date YYYY-MM-DD")
    parser.add_argument("name", help='holiday name, e.g. "Christmas Day"')
    parser.add_argument("--site", help="site code (default: global, every site)")


def _add_weekend_days(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--weekend-days",
        help="weekend pattern for this site, e.g. fri,sat or none "
        "(unstated: the named Saturday/Sunday assumption, echoed in the result)",
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "holidays", "holiday calendar and business days")
    create = leaf(leaves, "create", "add a holiday", _create)
    _add_identity(create)
    create.add_argument("--recurring", action="store_true", help="repeat every year")
    create.add_argument("--note", help="free-text note")
    list_leaf = leaf(leaves, "list", "list holidays (a site list includes global ones)", _list)
    list_leaf.add_argument("--year", type=int, help="expand recurring holidays into this year")
    list_leaf.add_argument("--site", help="site calendar to list (includes global holidays)")
    list_leaf.add_argument("--limit", type=int, default=500)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one stored holiday", _show)
    _add_identity(show)
    update = leaf(leaves, "update", "edit a holiday (only given fields change)", _update)
    _add_identity(update)
    update.add_argument("--new-date", help="move the stored date YYYY-MM-DD")
    update.add_argument("--new-name", help="rename the holiday")
    site_move = update.add_mutually_exclusive_group()
    site_move.add_argument("--new-site", help="move the holiday to this site")
    site_move.add_argument(
        "--global", dest="global_calendar", action="store_true", help="make it global"
    )
    recurrence = update.add_mutually_exclusive_group()
    recurrence.add_argument("--recurring", action="store_true", help="repeat every year")
    recurrence.add_argument("--once", action="store_true", help="stop repeating yearly")
    update.add_argument("--note", help="replace the note")
    delete = leaf(leaves, "delete", "delete a holiday", _delete)
    _add_identity(delete)
    check = leaf(leaves, "check", "is a date a business day? (exit 1 if not)", _check)
    check.add_argument("date", help="date YYYY-MM-DD")
    check.add_argument("--site", help="site calendar to judge against")
    _add_weekend_days(check)
    add = leaf(leaves, "add", "date N business days from a date", _add)
    add.add_argument("date", help="start date YYYY-MM-DD")
    add.add_argument("days", type=int, help="business days to move (may be negative)")
    add.add_argument("--site", help="site calendar to judge against")
    _add_weekend_days(add)
    count = leaf(leaves, "count", "count business days in a period", _count)
    count.add_argument("period_start", help="first date YYYY-MM-DD")
    count.add_argument("period_end", help="last date YYYY-MM-DD")
    count.add_argument("--site", help="site calendar to judge against")
    _add_weekend_days(count)
    next_leaf = leaf(leaves, "next", "next business day after a date", _next)
    next_leaf.add_argument("date", help="date YYYY-MM-DD")
    next_leaf.add_argument("--site", help="site calendar to judge against")
    _add_weekend_days(next_leaf)
    next_leaf.add_argument(
        "--inclusive", action="store_true", help="the date itself counts if it is a business day"
    )
