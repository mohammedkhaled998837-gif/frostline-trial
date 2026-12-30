"""Command groups for chambers, sensors, readings, and excursions."""

from __future__ import annotations

import argparse
from typing import Any

from frostline import chambers, chambers_monitoring
from frostline.command_common import add_handler
from frostline.command_common import emit_result as _emit_record
from frostline.command_common import emit_rows as _emit_rows
from frostline.render import print_table
from frostline.validation import parse_temp_milli

# ---------------------------------------------------------------------------
# Chamber commands
# ---------------------------------------------------------------------------


def _chamber_add(args: argparse.Namespace) -> int:
    record = chambers.create_chamber(
        args.conn,
        code=args.code,
        name=args.name,
        kind=args.kind,
        temp_min_milli=parse_temp_milli(args.min_temp, field="minimum temperature"),
        temp_max_milli=parse_temp_milli(args.max_temp, field="maximum temperature"),
        target_milli=parse_temp_milli(args.target_temp, field="target temperature"),
        severity_minor_limit_milli=parse_temp_milli(
            args.severity_minor_limit, field="severity minor limit"
        ),
        severity_major_limit_milli=parse_temp_milli(
            args.severity_major_limit, field="severity major limit"
        ),
        severity_sustained_minutes=args.severity_sustained_minutes,
        actor=args.actor,
    )
    return _emit_record(args, record)


def _chamber_list(args: argparse.Namespace) -> int:
    rows = chambers.list_chambers(
        args.conn, kind=args.kind, status=args.status, limit=args.limit, offset=args.offset
    )
    return _emit_rows(
        args, rows, ["code", "name", "kind", "temp_min", "target_temp", "temp_max", "status"]
    )


def _chamber_show(args: argparse.Namespace) -> int:
    return _emit_record(args, chambers.get_chamber(args.conn, args.code))


def _chamber_update(args: argparse.Namespace) -> int:
    record = chambers.update_chamber(
        args.conn,
        args.code,
        name=args.name,
        kind=args.kind,
        temp_min_milli=(
            parse_temp_milli(args.min_temp, field="minimum temperature")
            if args.min_temp is not None
            else None
        ),
        temp_max_milli=(
            parse_temp_milli(args.max_temp, field="maximum temperature")
            if args.max_temp is not None
            else None
        ),
        target_milli=(
            parse_temp_milli(args.target_temp, field="target temperature")
            if args.target_temp is not None
            else None
        ),
        severity_minor_limit_milli=(
            parse_temp_milli(args.severity_minor_limit, field="severity minor limit")
            if args.severity_minor_limit is not None
            else None
        ),
        severity_major_limit_milli=(
            parse_temp_milli(args.severity_major_limit, field="severity major limit")
            if args.severity_major_limit is not None
            else None
        ),
        severity_sustained_minutes=args.severity_sustained_minutes,
        status=args.status,
        actor=args.actor,
    )
    return _emit_record(args, record)


def _chamber_summary(args: argparse.Namespace) -> int:
    summary = chambers.chamber_summary(args.conn, args.code)
    if args.json:
        return _emit_record(args, summary)
    latest = summary.pop("latest_readings")
    _emit_record(args, summary)
    print()
    print_table(
        ["sensor_code", "sensor_status", "latest_temp", "latest_recorded_at", "in_range"],
        [
            [
                entry["sensor_code"],
                entry["sensor_status"],
                entry["latest_temp"] or "",
                entry["latest_recorded_at"] or "",
                "" if entry["in_range"] is None else entry["in_range"],
            ]
            for entry in latest
        ],
    )
    return 0


# ---------------------------------------------------------------------------
# Sensor commands
# ---------------------------------------------------------------------------


_sensor_add = add_handler(
    chambers.add_sensor,
    [
        ("chamber_code", "chamber"),
        ("code", "code"),
        ("name", "name"),
        ("installed_at", "installed_at"),
        ("last_calibrated_at", "last_calibrated_at"),
        ("calibration_due_at", "calibration_due_at"),
    ],
    empty_defaults=("name",),
)


def _sensor_list(args: argparse.Namespace) -> int:
    rows = chambers.list_sensors(
        args.conn,
        chamber_code=args.chamber,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    return _emit_rows(args, rows, ["code", "chamber_code", "name", "status", "calibration_due_at"])


def _sensor_show(args: argparse.Namespace) -> int:
    return _emit_record(args, chambers.get_sensor(args.conn, args.code))


def _sensor_status(args: argparse.Namespace) -> int:
    record = chambers.set_sensor_status(args.conn, args.code, status=args.status, actor=args.actor)
    return _emit_record(args, record)


def _sensor_calibrate(args: argparse.Namespace) -> int:
    record = chambers.calibrate_sensor(
        args.conn,
        args.code,
        calibrated_at=args.at,
        due_at=args.due_at,
        interval_days=args.interval_days,
        actor=args.actor,
    )
    return _emit_record(args, record)


def _sensor_calibration_due(args: argparse.Namespace) -> int:
    rows = chambers.calibration_due(args.conn, within_days=args.within_days, as_of=args.as_of)
    return _emit_rows(
        args,
        rows,
        ["code", "chamber_code", "status", "calibration_due_at", "days_until_due", "overdue"],
    )


# ---------------------------------------------------------------------------
# Reading commands
# ---------------------------------------------------------------------------


def _reading_add(args: argparse.Namespace) -> int:
    record = chambers_monitoring.record_reading(
        args.conn,
        sensor_code=args.sensor,
        temp_milli=parse_temp_milli(args.temp),
        recorded_at=args.at,
        source=args.source,
        actor=args.actor,
    )
    return _emit_record(args, record)


def _reading_list(args: argparse.Namespace) -> int:
    rows = chambers_monitoring.list_readings(
        args.conn,
        sensor_code=args.sensor,
        chamber_code=args.chamber,
        since=args.since,
        until=args.until,
        out_of_range_only=args.out_of_range,
        limit=args.limit,
        offset=args.offset,
    )
    return _emit_rows(
        args,
        rows,
        ["id", "sensor_code", "chamber_code", "recorded_at", "temp", "in_range", "source"],
    )


def _reading_history(args: argparse.Namespace) -> int:
    record = chambers_monitoring.temperature_history(
        args.conn,
        sensor_code=args.sensor,
        chamber_code=args.chamber,
        since=args.since,
        until=args.until,
    )
    return _emit_record(args, record)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register(subparsers: Any) -> None:
    """Register the chamber, sensor, reading, and excursion groups."""
    _register_chamber(subparsers)
    _register_sensor(subparsers)
    _register_reading(subparsers)
    _register_excursion(subparsers)


from frostline.chambers_cli_excursions import _excursion_ack as _excursion_ack  # noqa: E402, PLC0414
from frostline.chambers_cli_excursions import _excursion_list as _excursion_list  # noqa: E402, PLC0414
from frostline.chambers_cli_excursions import (  # noqa: E402
    _excursion_report as _excursion_report,  # noqa: PLC0414
)
from frostline.chambers_cli_excursions import (  # noqa: E402
    _excursion_resolve as _excursion_resolve,  # noqa: PLC0414
)
from frostline.chambers_cli_excursions import _excursion_show as _excursion_show  # noqa: E402, PLC0414
from frostline.chambers_cli_register import (  # noqa: E402
    _register_chamber,
    _register_excursion,
    _register_reading,
    _register_sensor,
)
