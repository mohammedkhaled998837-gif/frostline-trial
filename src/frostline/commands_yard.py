"""CLI group: yard (spots, vehicles, stays, reefer checks, reports).

Examples:
    frostline yard spot add YARD-01 --kind trailer --site MAIN
    frostline yard spot add PLUG-01 --kind reefer_plug
    frostline yard vehicle add TRK-100 --kind reefer_trailer \\
        --carrier FASTHAUL --setpoint -18.5 --tolerance 2
    frostline yard check-in TRK-100 PLUG-01 --appointment APT-2026-0001
    frostline yard temp-check TRK-100 -17.9
    frostline yard move TRK-100 YARD-02
    frostline yard check-out TRK-100
    frostline yard report occupancy
    frostline yard report dwell --since 2026-12-01 --until 2026-12-31
    frostline yard report reefer

Temperatures are Celsius with up to three decimals, stored as exact
integer milli-degrees. Timestamps are UTC ISO and may be backfilled
with ``--at`` when gate paperwork arrives late.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import yard, yard_reports
from frostline.command_common import add_handler, emit_result, emit_rows, group, leaf
from frostline.validation import parse_temp_milli

SPOT_COLUMNS = ["code", "name", "site_code", "kind", "status", "parked_plate"]
VEHICLE_COLUMNS = [
    "plate",
    "kind",
    "carrier_code",
    "status",
    "spot_code",
    "plugged",
    "appointment_number",
]
_spot_add = add_handler(
    yard.create_spot,
    [("code", "code"), ("name", "name"), ("site_code", "site"), ("kind", "kind"), ("note", "note")],
    empty_defaults=("name",),
)


def _spot_list(args: argparse.Namespace) -> int:
    rows = yard.list_spots(
        args.conn, status=args.status, kind=args.kind, search=args.search, limit=args.limit
    )
    return emit_rows(args, rows, SPOT_COLUMNS)


def _spot_show(args: argparse.Namespace) -> int:
    return emit_result(args, yard.get_spot(args.conn, args.code))


def _spot_status(args: argparse.Namespace) -> int:
    return emit_result(
        args, yard.set_spot_status(args.conn, args.code, status=args.status, actor=args.actor)
    )


def _vehicle_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.create_vehicle(
            args.conn,
            plate=args.plate,
            kind=args.kind,
            carrier_code=args.carrier,
            reefer_setpoint_milli=(
                parse_temp_milli(args.setpoint, field="reefer setpoint")
                if args.setpoint is not None
                else None
            ),
            tolerance_milli=(
                parse_temp_milli(args.tolerance, field="tolerance")
                if args.tolerance is not None
                else 2_000
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _vehicle_list(args: argparse.Namespace) -> int:
    rows = yard.list_vehicles(
        args.conn,
        status=args.status,
        kind=args.kind,
        carrier_code=args.carrier,
        parked=True if args.parked else None,
        search=args.search,
        limit=args.limit,
    )
    return emit_rows(args, rows, VEHICLE_COLUMNS)


def _vehicle_show(args: argparse.Namespace) -> int:
    return emit_result(args, yard.get_vehicle(args.conn, args.plate))


def _vehicle_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.set_vehicle_status(args.conn, args.plate, status=args.status, actor=args.actor),
    )


def _vehicle_setpoint(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.update_setpoint(
            args.conn,
            args.plate,
            reefer_setpoint_milli=parse_temp_milli(args.setpoint, field="reefer setpoint"),
            tolerance_milli=(
                parse_temp_milli(args.tolerance, field="tolerance")
                if args.tolerance is not None
                else None
            ),
            actor=args.actor,
        ),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "yard", "yard spots, vehicles, stays, reefer checks")
    _register_spots(leaves)
    _register_vehicles(leaves)
    check_in = leaf(leaves, "check-in", "park a vehicle on a spot", _check_in)
    check_in.add_argument("plate")
    check_in.add_argument("spot")
    check_in.add_argument("--at", help="check-in time, UTC ISO (default now)")
    check_in.add_argument("--appointment", help="dock appointment number served")
    check_in.add_argument("--note", default="")
    move = leaf(leaves, "move", "move a parked vehicle to another spot", _move)
    move.add_argument("plate")
    move.add_argument("spot")
    move.add_argument("--at", help="move time, UTC ISO (default now)")
    move.add_argument("--note", default="")
    check_out = leaf(leaves, "check-out", "check a vehicle out of the yard", _check_out)
    check_out.add_argument("plate")
    check_out.add_argument("--at", help="check-out time, UTC ISO (default now)")
    check_out.add_argument("--note", default="")
    link = leaf(leaves, "link", "link a parked stay to a dock appointment", _link)
    link.add_argument("plate")
    link.add_argument("appointment", nargs="?")
    link.add_argument("--unlink", action="store_true", help="clear the appointment link")
    temp = leaf(leaves, "temp-check", "record a reefer temperature check", _temp_check)
    temp.add_argument("plate")
    temp.add_argument("temp", help="temperature in Celsius, e.g. -17.9")
    temp.add_argument("--at", help="check time, UTC ISO (default now)")
    temp.add_argument("--note", default="")
    stays = leaf(leaves, "stays", "list yard stays", _stays)
    stays.add_argument("--status", choices=yard_reports.STAY_STATUSES)
    stays.add_argument("--plate")
    stays.add_argument("--limit", type=int, default=200)
    report = group(leaves, "report", "occupancy, dwell, and reefer reports")
    leaf(report, "occupancy", "spot and reefer-plug occupancy", _report_occupancy)
    dwell = leaf(report, "dwell", "parked ageing and completed-stay dwell", _report_dwell)
    _add_period(dwell)
    reefer = leaf(report, "reefer", "reefer checks, excursions, stale checks", _report_reefer)
    _add_period(reefer)
    reefer.add_argument("--stale-minutes", type=int, default=240)


from frostline.yard_stay_handlers import STAY_COLUMNS as STAY_COLUMNS  # noqa: E402, I001, PLC0414
from frostline.yard_stay_handlers import (  # noqa: E402
    _check_in,
    _check_out,
    _link,
    _move,
    _stays,
    _temp_check,
)
from frostline.yard_cli_register import (  # noqa: E402
    _add_period,
    _register_spots,
    _register_vehicles,
    _report_dwell,
    _report_occupancy,
    _report_reefer,
)
