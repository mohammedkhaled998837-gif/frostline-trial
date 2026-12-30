"""CLI handlers for yard stays: check-in, moves, and reefer checks.

Split from :mod:`frostline.commands_yard` (which owns the spot and
vehicle registry handlers and the ``register`` entry point) so each
module stays reviewable; re-exported there so handler resolution is
unchanged.
"""

from __future__ import annotations

import argparse

from frostline import yard
from frostline.command_scaffold import emit_result, emit_rows
from frostline.validation import parse_temp_milli

STAY_COLUMNS = [
    "plate",
    "vehicle_kind",
    "carrier_code",
    "spot_code",
    "status",
    "checked_in_at",
    "checked_out_at",
    "dwell_minutes",
]


def _check_in(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.check_in(
            args.conn,
            args.plate,
            args.spot,
            at=args.at,
            appointment_number=args.appointment,
            note=args.note,
            actor=args.actor,
        ),
    )


def _move(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.move_vehicle(
            args.conn, args.plate, args.spot, at=args.at, note=args.note, actor=args.actor
        ),
    )


def _check_out(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.check_out(args.conn, args.plate, at=args.at, note=args.note, actor=args.actor),
    )


def _link(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.link_appointment(
            args.conn,
            args.plate,
            None if args.unlink else args.appointment,
            actor=args.actor,
        ),
    )


def _temp_check(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        yard.record_temp_check(
            args.conn,
            args.plate,
            temp_milli=parse_temp_milli(args.temp, field="temperature"),
            at=args.at,
            note=args.note,
            actor=args.actor,
        ),
    )


def _stays(args: argparse.Namespace) -> int:
    rows = yard.list_stays(args.conn, status=args.status, plate=args.plate, limit=args.limit)
    return emit_rows(args, rows, STAY_COLUMNS)
