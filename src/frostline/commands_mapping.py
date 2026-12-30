"""CLI group: mapping (temperature mapping studies, calibration).

Examples:
    frostline mapping study create FZ-01 \\
        --from 2026-12-20T00:00:00Z --to 2026-12-22T00:00:00Z \\
        --protocol "loaded, doors cycled hourly" --tolerance 2 --min-readings 100
    frostline mapping placement add MAP-2026-0001 P1 --logger LOG-01 --zone door
    frostline mapping study start MAP-2026-0001
    frostline mapping readings import MAP-2026-0001 readings.csv
    frostline mapping analysis MAP-2026-0001
    frostline mapping study complete MAP-2026-0001
    frostline mapping calibration plan FZ-01-A --interval-days 180 --tolerance 0.5 --provider CalLab
    frostline mapping calibration record FZ-01-A --certificate CERT-1 \\
        --as-found 0.8 --as-left 0.1
    frostline mapping report overdue --within-days 30
    frostline mapping report drift

The readings CSV has a header row ``label,recorded_at,temp`` with
temperatures in Celsius. Errors on a certificate are signed Celsius
offsets (positive reads high), stored as exact milli-degrees.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Any

from frostline import mapping
from frostline.command_common import (
    emit_document,
    emit_result,
    emit_rows,
    group,
    leaf,
)
from frostline.errors import ValidationError
from frostline.validation import parse_temp_milli

STUDY_COLUMNS = [
    "number",
    "chamber_code",
    "status",
    "verdict",
    "window_start",
    "window_end",
    "tolerance",
]
PLACEMENT_COLUMNS = ["label", "sensor_code", "logger_code", "zone", "level", "reading_count"]
CALIBRATION_COLUMNS = [
    "sensor_code",
    "certificate_ref",
    "calibrated_at",
    "due_at",
    "result",
    "as_found",
    "as_left",
]


def _study_create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        mapping.create_study(
            args.conn,
            chamber_code=args.chamber,
            window_start=args.window_from,
            window_end=args.window_to,
            protocol=args.protocol,
            tolerance_milli=parse_temp_milli(args.tolerance, field="tolerance"),
            min_readings=args.min_readings,
            note=args.note,
            actor=args.actor,
        ),
    )


def _study_list(args: argparse.Namespace) -> int:
    rows = mapping.list_studies(
        args.conn, chamber_code=args.chamber, status=args.status, limit=args.limit
    )
    return emit_rows(args, rows, STUDY_COLUMNS)


def _study_show(args: argparse.Namespace) -> int:
    return emit_result(args, mapping.get_study(args.conn, args.number))


def _study_start(args: argparse.Namespace) -> int:
    return emit_result(args, mapping.start_study(args.conn, args.number, actor=args.actor))


def _study_complete(args: argparse.Namespace) -> int:
    result = mapping.complete_study(args.conn, args.number, actor=args.actor)
    return emit_document(args, result, exclude=("analysis",))


def _study_cancel(args: argparse.Namespace) -> int:
    return emit_result(args, mapping.cancel_study(args.conn, args.number, actor=args.actor))


def _placement_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        mapping.add_placement(
            args.conn,
            args.number,
            label=args.label,
            sensor_code=args.sensor,
            logger_code=args.logger or "",
            zone=args.zone,
            level=args.level,
            height_mm=args.height_mm,
            note=args.note,
            actor=args.actor,
        ),
    )


def _placement_list(args: argparse.Namespace) -> int:
    return emit_rows(args, mapping.list_placements(args.conn, args.number), PLACEMENT_COLUMNS)


def _readings_import(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read readings file {path}: {exc}") from None
    rows = [
        {
            "label": (row.get("label") or "").strip(),
            "recorded_at": (row.get("recorded_at") or "").strip(),
            "temp_milli": parse_temp_milli(
                (row.get("temp") or "").strip(), field=f"line {line_number} temp"
            ),
        }
        for line_number, row in enumerate(csv.DictReader(text.splitlines()), start=2)
    ]
    return emit_result(
        args, mapping.import_readings(args.conn, args.number, rows, actor=args.actor)
    )


def _readings_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        mapping.add_reading(
            args.conn,
            args.number,
            label=args.label,
            recorded_at=args.at,
            temp_milli=parse_temp_milli(args.temp, field="temperature"),
            actor=args.actor,
        ),
    )


def _calibration_plan(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        mapping.set_calibration_plan(
            args.conn,
            args.sensor,
            interval_days=args.interval_days,
            tolerance_milli=parse_temp_milli(args.tolerance, field="tolerance"),
            provider=args.provider,
            active=not args.inactive,
            note=args.note,
            actor=args.actor,
        ),
    )


def _calibration_record(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        mapping.record_calibration(
            args.conn,
            args.sensor,
            certificate_ref=args.certificate,
            as_found_milli=parse_temp_milli(args.as_found, field="as-found error"),
            as_left_milli=parse_temp_milli(args.as_left, field="as-left error"),
            calibrated_at=args.at,
            tolerance_milli=(
                parse_temp_milli(args.tolerance, field="tolerance")
                if args.tolerance is not None
                else None
            ),
            interval_days=args.interval_days,
            provider=args.provider,
            note=args.note,
            actor=args.actor,
        ),
    )


def _calibration_list(args: argparse.Namespace) -> int:
    rows = mapping.list_calibrations(args.conn, sensor_code=args.sensor, limit=args.limit)
    return emit_rows(args, rows, CALIBRATION_COLUMNS)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "mapping", "temperature mapping studies and calibration")
    _register_studies(leaves)
    _register_placements(leaves)
    _register_readings(leaves)
    analysis = leaf(leaves, "analysis", "uniformity analysis for a study", _analysis)
    analysis.add_argument("number")
    _register_calibration(leaves)
    report = group(leaves, "report", "uniformity, overdue, and drift reports")
    uniformity = leaf(
        report, "uniformity", "latest completed study per chamber", _report_uniformity
    )
    uniformity.add_argument("--chamber")
    overdue = leaf(report, "overdue", "sensors due for calibration", _report_overdue)
    overdue.add_argument("--within-days", type=int, default=30)
    overdue.add_argument("--as-of", help="ageing moment, UTC ISO timestamp")
    drift = leaf(report, "drift", "sensor drift between certificates", _report_drift)
    drift.add_argument("--sensor")


from frostline.mapping_cli_register import (  # noqa: E402
    _register_calibration,
    _register_placements,
    _register_readings,
    _register_studies,
)
from frostline.mapping_cli_reports import (  # noqa: E402
    _analysis,
    _report_drift,
    _report_overdue,
    _report_uniformity,
)
