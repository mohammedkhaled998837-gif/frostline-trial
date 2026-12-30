"""Report handlers and CLI registration for the yard group.

Split from :mod:`frostline.commands_yard` (which owns the remaining
leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import yard, yard_reports
from frostline.command_common import emit_document, emit_report_rows, group, leaf
from frostline.commands_yard import (
    STAY_COLUMNS,
    _spot_add,
    _spot_list,
    _spot_show,
    _spot_status,
    _vehicle_add,
    _vehicle_list,
    _vehicle_setpoint,
    _vehicle_show,
    _vehicle_status,
)


def _report_occupancy(args: argparse.Namespace) -> int:
    report = yard.occupancy_report(args.conn)
    return emit_document(
        args,
        report,
        exclude=("kinds",),
        sections=(
            ("By kind", "kinds", ["kind", "spots", "active", "occupied", "free", "occupancy_bp"]),
        ),
    )


def _report_dwell(args: argparse.Namespace) -> int:
    report = yard.dwell_report(args.conn, since=args.since, until=args.until, as_of=args.as_of)
    return emit_report_rows(args, report, report["parked"], STAY_COLUMNS)


def _report_reefer(args: argparse.Namespace) -> int:
    report = yard.reefer_report(
        args.conn,
        since=args.since,
        until=args.until,
        as_of=args.as_of,
        stale_minutes=args.stale_minutes,
    )
    return emit_report_rows(
        args,
        report,
        report["parked_reefers"],
        ["plate", "kind", "spot_code", "plugged", "last_checked_at", "stale"],
    )


def _add_period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", help="period start, UTC ISO timestamp")
    parser.add_argument("--until", help="period end, UTC ISO timestamp")
    parser.add_argument("--as-of", help="ageing moment, UTC ISO timestamp")


def _register_spots(leaves: Any) -> None:
    sub = group(leaves, "spot", "yard spot registry")
    add = leaf(sub, "add", "register a yard spot", _spot_add)
    add.add_argument("code")
    add.add_argument("--name", default="")
    add.add_argument("--site", help="site code the spot belongs to")
    add.add_argument("--kind", choices=yard_reports.SPOT_KINDS, default="trailer")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list yard spots", _spot_list)
    listing.add_argument("--status", choices=yard_reports.SPOT_STATUSES)
    listing.add_argument("--kind", choices=yard_reports.SPOT_KINDS)
    listing.add_argument("--search")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a yard spot", _spot_show)
    show.add_argument("code")
    status = leaf(sub, "status", "set spot active/maintenance/retired", _spot_status)
    status.add_argument("code")
    status.add_argument("status", choices=yard_reports.SPOT_STATUSES)


def _register_vehicles(leaves: Any) -> None:
    sub = group(leaves, "vehicle", "yard vehicle registry")
    add = leaf(sub, "add", "register a trailer or container", _vehicle_add)
    add.add_argument("plate")
    add.add_argument("--kind", choices=yard_reports.VEHICLE_KINDS, default="trailer")
    add.add_argument("--carrier", help="carrier code that owns the equipment")
    add.add_argument("--setpoint", help="reefer setpoint in Celsius, e.g. -18.5")
    add.add_argument("--tolerance", help="excursion tolerance in Celsius (default 2)")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list yard vehicles", _vehicle_list)
    listing.add_argument("--status", choices=yard_reports.VEHICLE_STATUSES)
    listing.add_argument("--kind", choices=yard_reports.VEHICLE_KINDS)
    listing.add_argument("--carrier")
    listing.add_argument("--parked", action="store_true", help="only vehicles in the yard")
    listing.add_argument("--search")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a yard vehicle", _vehicle_show)
    show.add_argument("plate")
    status = leaf(sub, "status", "set vehicle active/maintenance/retired", _vehicle_status)
    status.add_argument("plate")
    status.add_argument("status", choices=yard_reports.VEHICLE_STATUSES)
    setpoint = leaf(sub, "setpoint", "change a reefer setpoint", _vehicle_setpoint)
    setpoint.add_argument("plate")
    setpoint.add_argument("setpoint", help="setpoint in Celsius, e.g. -20")
    setpoint.add_argument("--tolerance", help="excursion tolerance in Celsius")
