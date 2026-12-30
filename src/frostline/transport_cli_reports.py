"""CLI leaves for transport reports and temperature checks.

Split from :mod:`frostline.commands_transport` (which owns the route
and stop leaves and ``register``) so each module stays reviewable;
``commands_transport`` re-exports these names so the registration
module and any other caller see one transport CLI module.
"""

from __future__ import annotations

import argparse

from frostline import transport
from frostline.command_scaffold import emit_report_rows, emit_result
from frostline.validation import parse_temp_milli

COST_COLUMNS = [
    "number",
    "route_date",
    "vehicle_plate",
    "status",
    "total_cost_cents",
    "stop_count",
    "delivered_stops",
    "cost_per_stop_cents",
    "cost_per_delivered_order_cents",
    "cost_per_received_unit_cents",
]
EXCEPTION_COLUMNS = [
    "route_number",
    "route_date",
    "sequence",
    "order_reference",
    "customer_code",
    "kind",
    "expected_qty",
    "received_qty",
    "short_qty",
]
TEMP_COLUMNS = ["route_number", "checked_at", "temperature", "excursion", "note"]


def _temp_check(args: argparse.Namespace) -> int:
    report = transport.record_temp_check(
        args.conn,
        route_number=args.number,
        temp_milli=parse_temp_milli(args.temp),
        at=args.at,
        note=args.note,
        actor=args.actor,
    )
    return emit_report_rows(args, report, report["checks"], TEMP_COLUMNS)


def _report_cost(args: argparse.Namespace) -> int:
    report = transport.cost_report(args.conn, since=args.since, until=args.until)
    return emit_report_rows(args, report, report["routes"], COST_COLUMNS)


def _report_on_time(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        transport.on_time_report(
            args.conn,
            since=args.since,
            until=args.until,
            grace_minutes=args.grace_minutes,
        ),
    )


def _report_exceptions(args: argparse.Namespace) -> int:
    report = transport.exceptions_report(args.conn, since=args.since, until=args.until)
    return emit_report_rows(args, report, report["exceptions"], EXCEPTION_COLUMNS)


def _report_temp(args: argparse.Namespace) -> int:
    report = transport.temp_report(
        args.conn, route_number=args.number, since=args.since, until=args.until
    )
    return emit_report_rows(args, report, report["checks"], TEMP_COLUMNS)
