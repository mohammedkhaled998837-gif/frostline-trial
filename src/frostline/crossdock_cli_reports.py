"""Crossdock CLI report handlers: board, dwell, exceptions, throughput.

Split out of :mod:`frostline.commands_crossdock`, which keeps the
lane and flow handlers and re-exports the names here, so the CLI
registration imports them from either module. This module owns
the report leaf handlers and the flow and board column lists
they render with.
"""

from __future__ import annotations

import argparse

from frostline import crossdock_reports
from frostline.command_common import emit_report_rows, emit_result

FLOW_COLUMNS = [
    "number",
    "status",
    "lane_code",
    "receipt_reference",
    "sku",
    "order_reference",
    "expected_qty",
    "staged_qty",
    "allocated_qty",
    "dispatched_qty",
    "remaining_in_lane",
    "dwell_minutes",
    "sla_breached",
]
BOARD_COLUMNS = [
    "location_code",
    "status",
    "dwell_sla_minutes",
    "open_flows",
    "staged_units",
    "oldest_dwell_minutes",
    "breaching_flows",
    "exception_flows",
]


def _report_board(args: argparse.Namespace) -> int:
    report = crossdock_reports.lane_board(args.conn, as_of=args.as_of)
    return emit_report_rows(args, report, report["lanes"], BOARD_COLUMNS)


def _report_dwell(args: argparse.Namespace) -> int:
    report = crossdock_reports.dwell_report(args.conn, as_of=args.as_of)
    return emit_report_rows(args, report, report["flows"], FLOW_COLUMNS)


def _report_exceptions(args: argparse.Namespace) -> int:
    report = crossdock_reports.exceptions_report(args.conn)
    return emit_report_rows(args, report, report["flows"], FLOW_COLUMNS)


def _report_throughput(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock_reports.throughput_report(args.conn, since=args.since, until=args.until),
    )
