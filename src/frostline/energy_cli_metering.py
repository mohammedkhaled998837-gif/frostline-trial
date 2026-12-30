"""CLI leaf handlers for energy meters and readings.

Split from :mod:`frostline.commands_energy` (which owns the tariff,
allocation, and registration leaves) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import energy
from frostline.command_common import list_handler
from frostline.command_scaffold import emit_result
from frostline.errors import ValidationError


def _meter_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        energy.create_meter(
            args.conn,
            code=args.code,
            name=args.name,
            chamber_code=args.chamber,
            site_code=args.site,
            serial_number=args.serial,
            installed_on=args.installed_on,
            note=args.note,
            actor=args.actor,
        ),
    )


_meter_list = list_handler(
    energy.list_meters,
    [
        "code",
        "name",
        "scope",
        "chamber_code",
        "site_code",
        "status",
        "last_read_at",
        "last_cumulative_kwh",
    ],
    (
        ("status", "status"),
        ("chamber_code", "chamber"),
        ("site_code", "site"),
        ("limit", "limit"),
    ),
)


def _meter_show(args: argparse.Namespace) -> int:
    return emit_result(args, energy.get_meter(args.conn, args.code))


def _meter_retire(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        energy.retire_meter(args.conn, args.code, retired_on=args.on, actor=args.actor),
    )


def _reading_add(args: argparse.Namespace) -> int:
    if (args.kwh is None) == (args.milli_kwh is None):
        raise ValidationError("give exactly one of --kwh or --milli-kwh")
    cumulative = energy.parse_kwh_milli(args.kwh) if args.kwh is not None else args.milli_kwh
    return emit_result(
        args,
        energy.record_reading(
            args.conn,
            args.meter,
            cumulative_milli_kwh=cumulative,
            read_at=args.at,
            reading_kind=args.kind,
            note=args.note,
            actor=args.actor,
        ),
    )


_reading_list = list_handler(
    energy.list_readings,
    ["id", "read_at", "cumulative_kwh", "reading_kind", "actor", "note"],
    (("limit", "limit"),),
    positional=("meter",),
)
