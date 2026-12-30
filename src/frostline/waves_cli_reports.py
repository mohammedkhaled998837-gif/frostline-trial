"""CLI leaf handlers and registration for the waves report group.

Split from :mod:`frostline.commands_waves` (which owns the other
waves leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import waves_reports
from frostline.command_common import emit_result, emit_rows, group, leaf

PROGRESS_COLUMNS = [
    "wave",
    "status",
    "orders",
    "qty_ordered",
    "qty_reserved",
    "qty_picked",
    "picked_pct",
]
LOCATION_COLUMNS = [
    "location_code",
    "chamber_code",
    "aisle",
    "rack",
    "level",
    "orders",
    "reserved_units",
    "picked_units",
]
AGING_COLUMNS = [
    "wave",
    "order_reference",
    "customer_code",
    "member_status",
    "added_at",
    "age_days",
]


def _report_progress(args: argparse.Namespace) -> int:
    report = waves_reports.wave_progress(args.conn)
    if args.json:
        return emit_result(args, report)
    return emit_rows(args, report["waves"], PROGRESS_COLUMNS)


def _report_locations(args: argparse.Namespace) -> int:
    report = waves_reports.location_picks(args.conn, args.number)
    if args.json:
        return emit_result(args, report)
    return emit_rows(args, report["locations"], LOCATION_COLUMNS)


def _report_aging(args: argparse.Namespace) -> int:
    report = waves_reports.order_aging(args.conn, as_of=args.as_of)
    if args.json:
        return emit_result(args, report)
    return emit_rows(args, report["orders"], AGING_COLUMNS)


def _register_report(waves_group: Any) -> None:
    report = group(waves_group, "report", "Wave reports")
    leaf(report, "progress", "Open waves with unit progress", _report_progress)
    locations = leaf(
        report, "locations", "Picks per location (one wave or all open)", _report_locations
    )
    locations.add_argument("number", nargs="?")
    aging = leaf(report, "aging", "Orders waiting in open waves by age", _report_aging)
    aging.add_argument("--as-of", help="evaluate as of this timestamp")
