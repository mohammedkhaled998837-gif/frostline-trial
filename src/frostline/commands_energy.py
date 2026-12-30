"""CLI group: energy (meters, readings, tariffs, allocation).

Examples:
    frostline energy meter add FZ1-METER "Freezer 1 compressor" --chamber FZ-01
    frostline energy meter add SITE-METER "Whole site" --site EAST
    frostline energy reading add FZ1-METER --kwh 1234.567 --at 2026-12-01T00:00:00Z
    frostline energy reading add FZ1-METER --kwh 0.000 --kind replacement
    frostline energy tariff add STD-2026 "Standard 2026" \\
        --cents-per-kwh 18 --from 2026-01-01
    frostline energy consumption FZ1-METER --from 2026-12-01 --to 2026-12-31
    frostline energy allocate --from 2026-12-01 --to 2026-12-31
    frostline energy efficiency --from 2026-12-01 --to 2026-12-31
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import energy, energy_allocation
from frostline.command_common import (
    emit_document,
    emit_report_rows,
    emit_result,
    group,
    leaf,
    list_handler,
)


def _tariff_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        energy_allocation.create_tariff(
            args.conn,
            code=args.code,
            name=args.name,
            cents_per_kwh=args.cents_per_kwh,
            effective_from=args.effective_from,
            effective_to=args.effective_to,
            note=args.note,
            actor=args.actor,
        ),
    )


_tariff_list = list_handler(
    energy_allocation.list_tariffs,
    ["code", "name", "cents_per_kwh", "effective_from", "effective_to"],
)


def _consumption(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        energy.meter_consumption(
            args.conn, args.meter, period_start=args.period_from, period_end=args.period_to
        ),
    )


def _allocate(args: argparse.Namespace) -> int:
    report = energy_allocation.allocate_energy_cost(
        args.conn,
        period_start=args.period_from,
        period_end=args.period_to,
        tariff_code=args.tariff,
        meter_code=args.meter,
    )
    return emit_document(
        args,
        report,
        exclude=("meters", "customers"),
        sections=(
            ("Customers", "customers", ["customer_code", "unit_days", "allocated_cents"]),
            (
                "Meters",
                "meters",
                [
                    "meter_code",
                    "scope",
                    "consumption_kwh",
                    "cost_cents",
                    "allocated_cents",
                    "unallocated_cents",
                    "complete",
                ],
            ),
        ),
    )


def _efficiency(args: argparse.Namespace) -> int:
    report = energy_allocation.efficiency_report(
        args.conn, period_start=args.period_from, period_end=args.period_to
    )
    if args.json:
        return emit_result(args, report)
    columns = [
        "consumption_kwh",
        "unit_days",
        "milli_kwh_per_unit_day",
        "previous_milli_kwh_per_unit_day",
        "delta_basis_points",
        "complete",
    ]
    return emit_report_rows(
        args, report, report["chambers"], ["chamber_code", "chamber_kind", *columns]
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "energy", "meters, readings, tariffs, allocation")
    _register_meters(leaves)
    _register_readings(leaves)
    _register_tariffs(leaves)
    consumption = leaf(leaves, "consumption", "meter consumption for a period", _consumption)
    consumption.add_argument("meter")
    consumption.add_argument("--from", dest="period_from", required=True)
    consumption.add_argument("--to", dest="period_to", required=True)
    allocate = leaf(leaves, "allocate", "allocate energy cost to customers", _allocate)
    allocate.add_argument("--from", dest="period_from", required=True)
    allocate.add_argument("--to", dest="period_to", required=True)
    allocate.add_argument("--tariff")
    allocate.add_argument("--meter")
    efficiency = leaf(leaves, "efficiency", "kWh per unit-day report", _efficiency)
    efficiency.add_argument("--from", dest="period_from", required=True)
    efficiency.add_argument("--to", dest="period_to", required=True)


def _register_meters(leaves: Any) -> None:
    sub = group(leaves, "meter", "meter registry")
    add = leaf(sub, "add", "register a meter", _meter_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--chamber")
    add.add_argument("--site")
    add.add_argument("--serial", default="")
    add.add_argument("--installed-on")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list meters", _meter_list)
    listing.add_argument("--status", choices=energy.METER_STATUSES)
    listing.add_argument("--chamber")
    listing.add_argument("--site")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(sub, "show", "show a meter", _meter_show)
    show.add_argument("code")
    retire = leaf(sub, "retire", "retire a meter", _meter_retire)
    retire.add_argument("code")
    retire.add_argument("--on", help="retirement date YYYY-MM-DD")


def _register_readings(leaves: Any) -> None:
    sub = group(leaves, "reading", "cumulative meter readings")
    add = leaf(sub, "add", "record a reading", _reading_add)
    add.add_argument("meter")
    add.add_argument("--kwh", help="cumulative dial value in kWh, e.g. 1234.567")
    add.add_argument("--milli-kwh", type=int, help="cumulative dial value in milli-kWh")
    add.add_argument("--at", help="reading timestamp, e.g. 2026-12-01T00:00:00Z")
    add.add_argument("--kind", default="normal", choices=energy.READING_KINDS)
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list readings, newest first", _reading_list)
    listing.add_argument("meter")
    listing.add_argument("--limit", type=int, default=100)


def _register_tariffs(leaves: Any) -> None:
    sub = group(leaves, "tariff", "flat energy tariffs")
    add = leaf(sub, "add", "register a tariff", _tariff_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--cents-per-kwh", type=int, required=True)
    add.add_argument("--from", dest="effective_from", required=True)
    add.add_argument("--to", dest="effective_to")
    add.add_argument("--note", default="")
    leaf(sub, "list", "list tariffs", _tariff_list)


# Meter and reading handlers live in ``energy_cli_metering`` (split for
# size); re-exported here so existing imports are unchanged.
from frostline.energy_cli_metering import (  # noqa: E402
    _meter_add,
    _meter_list,
    _meter_retire,
    _meter_show,
    _reading_add,
    _reading_list,
)
