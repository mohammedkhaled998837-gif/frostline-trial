"""Dock report leaf handlers: utilization, punctuality, detention.

Split from :mod:`frostline.commands_dock` (which owns the remaining
leaf handlers and registration) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import dock_reports
from frostline.command_scaffold import emit_document, emit_report_rows, emit_result


def _report_utilization(args: argparse.Namespace) -> int:
    report = dock_reports.door_utilization(args.conn, since=args.since, until=args.until)
    return emit_report_rows(
        args,
        report,
        report["doors"],
        [
            "door_code",
            "kind",
            "appointments",
            "booked_minutes",
            "occupied_minutes",
            "booked_basis_points",
            "no_shows",
            "cancelled",
        ],
    )


def _report_punctuality(args: argparse.Namespace) -> int:
    report = dock_reports.carrier_punctuality(args.conn, since=args.since, until=args.until)
    return emit_report_rows(
        args,
        report,
        report["carriers"],
        [
            "carrier_code",
            "appointments",
            "arrivals",
            "on_time",
            "early",
            "late",
            "no_shows",
            "on_time_basis_points",
        ],
    )


def _report_detention(args: argparse.Namespace) -> int:
    report = dock_reports.detention_totals(args.conn, since=args.since, until=args.until)
    if args.json:
        return emit_result(args, report)
    return emit_document(
        args,
        report,
        exclude=("carriers",),
        sections=(
            (
                "Carriers",
                "carriers",
                ["carrier_code", "completed", "detained", "detention_minutes", "detention"],
            ),
        ),
    )


def _add_period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", required=True, help="first date YYYY-MM-DD (inclusive)")
    parser.add_argument("--until", required=True, help="last date YYYY-MM-DD (inclusive)")
