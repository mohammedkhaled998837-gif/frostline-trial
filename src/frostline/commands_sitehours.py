"""CLI group: site time zones and opening hours.

Examples:
    frostline site-hours set-timezone NORTH Africa/Cairo
    frostline site-hours set-day NORTH monday 08:00 17:00
    frostline site-hours set-day NORTH friday 22:00 06:00
    frostline site-hours close-day NORTH sunday
    frostline site-hours show NORTH
    frostline site-hours list
    frostline site-hours check NORTH --at 2026-12-28T06:30:00Z
    frostline site-hours delete NORTH

Windows are local wall-clock times in the site's time zone, read
half-open: open at the opening minute, closed again at the closing
minute. A close earlier than the open runs overnight into the next
day. ``check`` exits 0 while the site is open and 1 while it is
closed, so scripts can gate work on it; it judges the weekly
pattern only, not the holiday calendar.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import sitehours
from frostline.command_common import emit_result, emit_rows, group, leaf

_PROFILE_COLUMNS = ["site_code", "timezone", "open_days", "note"]


def _set_timezone(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        sitehours.set_timezone(
            args.conn, args.site, args.timezone, note=args.note, actor=args.actor
        ),
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, sitehours.get_hours(args.conn, args.site))


def _list(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        sitehours.list_profiles(args.conn, limit=args.limit, offset=args.offset),
        _PROFILE_COLUMNS,
    )


def _set_day(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        sitehours.set_day(
            args.conn, args.site, args.weekday, args.opens_at, args.closes_at, actor=args.actor
        ),
    )


def _close_day(args: argparse.Namespace) -> int:
    return emit_result(
        args, sitehours.close_day(args.conn, args.site, args.weekday, actor=args.actor)
    )


def _check(args: argparse.Namespace) -> int:
    result = sitehours.check_open(args.conn, args.site, args.at)
    emit_result(args, result)
    return 0 if result["open"] else 1


def _delete(args: argparse.Namespace) -> int:
    return emit_result(args, sitehours.delete_profile(args.conn, args.site, actor=args.actor))


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "site-hours", "site time zones and opening hours")
    set_timezone = leaf(
        leaves, "set-timezone", "create a site hours profile or move its time zone", _set_timezone
    )
    set_timezone.add_argument("site", help="site code, e.g. NORTH")
    set_timezone.add_argument(
        "timezone",
        nargs="?",
        help="IANA time zone, e.g. Africa/Cairo (default: the site register's zone)",
    )
    set_timezone.add_argument("--note", help="free-text note")
    show = leaf(leaves, "show", "show a site's time zone and weekly hours", _show)
    show.add_argument("site", help="site code, e.g. NORTH")
    list_leaf = leaf(leaves, "list", "list published site hours profiles", _list)
    list_leaf.add_argument("--limit", type=int, default=500)
    list_leaf.add_argument("--offset", type=int, default=0)
    set_day = leaf(leaves, "set-day", "publish one weekday's opening window", _set_day)
    set_day.add_argument("site", help="site code, e.g. NORTH")
    set_day.add_argument("weekday", help="weekday name or 0-6, Monday first")
    set_day.add_argument("opens_at", help="local opening time HH:MM")
    set_day.add_argument("closes_at", help="local closing time HH:MM (24:00 allowed)")
    close_day = leaf(leaves, "close-day", "close one weekday outright", _close_day)
    close_day.add_argument("site", help="site code, e.g. NORTH")
    close_day.add_argument("weekday", help="weekday name or 0-6, Monday first")
    check = leaf(leaves, "check", "is the site open at an instant? (exit 1 if closed)", _check)
    check.add_argument("site", help="site code, e.g. NORTH")
    check.add_argument("--at", help="UTC ISO instant (default: now)")
    delete = leaf(leaves, "delete", "delete a site's hours profile and pattern", _delete)
    delete.add_argument("site", help="site code, e.g. NORTH")
