"""Commands for reports, CSV transfer, backups, and doctor.

These are the operator's window into the warehouse and the safety net
under it: ``report`` answers questions, ``export``/``import`` move
data in and out as CSV, ``backup`` protects the database file, and
``doctor`` flags inconsistency. The audit trail has its own group in
``commands_audit``.
"""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import Any

from frostline import reports
from frostline.render import emit, print_table
from frostline.timeutil import parse_date, today_utc


def _default_window(args: argparse.Namespace) -> tuple[str, str]:
    today = today_utc()
    start = args.from_date or (today - timedelta(days=6)).isoformat()
    end = args.to_date or today.isoformat()
    return start, end


# -- report ---------------------------------------------------------------


def _report_dashboard(args: argparse.Namespace) -> int:
    day = parse_date(args.date, field="date") if args.date else None
    result = reports.dashboard(args.conn, today=day)
    if args.json:
        emit(result, as_json=True)
        return 0
    flat: dict[str, Any] = {}
    for key, value in result.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                flat[f"{key}.{sub_key}"] = sub_value
        elif isinstance(value, list):
            flat[key] = len(value)
        else:
            flat[key] = value
    emit(flat, as_json=False)
    if result["receipts_expected_today"]:
        print("\nReceipts expected today:")
        print_table(
            ["reference", "customer", "status", "expected_at", "dock_door"],
            [
                [r["reference"], r["customer_code"], r["status"], r["expected_at"], r["dock_door"]]
                for r in result["receipts_expected_today"]
            ],
        )
    return 0


def _report_occupancy(args: argparse.Namespace) -> int:
    rows = reports.occupancy_by_chamber(args.conn)
    if args.json:
        emit(rows, as_json=True)
    else:
        print_table(
            [
                "chamber",
                "kind",
                "status",
                "locations",
                "capacity",
                "used",
                "free",
                "utilization %",
                "uncapacitated units",
            ],
            [
                [
                    r["chamber_code"],
                    r["kind"],
                    r["status"],
                    r["locations"],
                    r["capacity_units"],
                    r["used_capacity_units"],
                    r["free_capacity_units"],
                    r["utilization_percent"],
                    r["used_uncapacitated_units"],
                ]
                for r in rows
            ],
        )
    return 0


def _report_compliance(args: argparse.Namespace) -> int:
    start, end = _default_window(args)
    result = reports.temperature_compliance(args.conn, start=start, end=end)
    if args.json:
        emit(result, as_json=True)
    else:
        print(f"Temperature compliance {result['from']} to {result['to']}")
        print_table(
            [
                "chamber",
                "readings",
                "out of range",
                "compliance %",
                "excursions",
                "excursion minutes",
            ],
            [
                [
                    r["chamber_code"],
                    r["readings"],
                    r["out_of_range_readings"],
                    r["compliance_percent"],
                    r["excursions"],
                    r["excursion_minutes"],
                ]
                for r in result["chambers"]
            ],
        )
    return 0


def _report_throughput(args: argparse.Namespace) -> int:
    start, end = _default_window(args)
    result = reports.throughput(args.conn, start=start, end=end)
    if args.json:
        emit(result, as_json=True)
    else:
        print_table(
            ["date", "received", "picked", "shipped"],
            [[d["date"], d["received"], d["picked"], d["shipped"]] for d in result["days"]],
        )
        totals = result["totals"]
        print(
            f"Totals: received {totals['received']}, picked {totals['picked']}, "
            f"shipped {totals['shipped']}"
        )
    return 0


def _report_statement(args: argparse.Namespace) -> int:
    result = reports.customer_statement(args.conn, customer_code=args.customer)
    if args.json:
        emit(result, as_json=True)
        return 0
    for statement in result["statements"]:
        print(
            f"{statement['customer_code']} {statement['customer_name']}: "
            f"{statement['total_units']} units "
            f"({statement['total_available']} available, "
            f"{statement['total_reserved']} reserved), "
            f"earliest expiry {statement['earliest_expiry'] or 'none'}"
        )
        print_table(
            ["sku", "lot", "expiry", "location", "chamber", "qty", "reserved", "available"],
            [
                [
                    line["sku"],
                    line["lot_code"],
                    line["expiry_date"],
                    line["location_code"],
                    line["chamber_code"],
                    line["qty_units"],
                    line["reserved_units"],
                    line["available_units"],
                ]
                for line in statement["lines"]
            ],
        )
        print()
    if not result["statements"]:
        print("(no customers)")
    return 0


def _report_valuation(args: argparse.Namespace) -> int:
    result = reports.inventory_valuation(args.conn)
    if args.json:
        emit(result, as_json=True)
        return 0
    for title, key, label in (
        ("By customer", "by_customer", "customer_code"),
        ("By temperature class", "by_temp_class", "temp_class"),
        ("By chamber", "by_chamber", "chamber_code"),
    ):
        print(title)
        print_table(
            [label, "units", "reserved", "available", "weight kg", "lots", "products"],
            [
                [
                    r[label],
                    r["units_on_hand"],
                    r["units_reserved"],
                    r["units_available"],
                    r["weight_kg"],
                    r["lots"],
                    r["products"],
                ]
                for r in result[key]
            ],
        )
        print()
    return 0


from frostline.reports_cli_backup import _backup_create as _backup_create  # noqa: E402, PLC0414
from frostline.reports_cli_backup import _backup_list as _backup_list  # noqa: E402, PLC0414
from frostline.reports_cli_backup import _backup_restore as _backup_restore  # noqa: E402, PLC0414
from frostline.reports_cli_backup import _doctor as _doctor  # noqa: E402, PLC0414
from frostline.reports_cli_register import (  # noqa: E402
    _add_window as _add_window,  # noqa: PLC0414
)
from frostline.reports_cli_register import _export as _export  # noqa: E402, PLC0414
from frostline.reports_cli_register import _import as _import  # noqa: E402, PLC0414
from frostline.reports_cli_register import (  # noqa: E402
    _register_backup,
    _register_report,
    _register_transfer,
)


def register(subparsers: Any) -> None:
    _register_report(subparsers)
    _register_transfer(subparsers)
    _register_backup(subparsers)
