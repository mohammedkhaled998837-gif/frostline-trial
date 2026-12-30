"""Analysis and report handlers for the mapping CLI group.

Split from :mod:`frostline.commands_mapping` (which keeps registration
and re-exports these names) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import mapping_reports
from frostline.command_common import emit_document, emit_report_rows


def _analysis(args: argparse.Namespace) -> int:
    analysis = mapping_reports.analyse_study(args.conn, args.number)
    return emit_document(
        args,
        analysis,
        exclude=("placements",),
        sections=(
            (
                "Placements",
                "placements",
                ["label", "reading_count", "mean_milli", "deviation_milli", "in_band_bp"],
            ),
        ),
    )


def _report_uniformity(args: argparse.Namespace) -> int:
    report = mapping_reports.uniformity_report(args.conn, chamber_code=args.chamber)
    return emit_report_rows(
        args,
        report,
        report["chambers"],
        ["chamber_code", "study_number", "verdict", "spread_milli", "hot_spot", "cold_spot"],
    )


def _report_overdue(args: argparse.Namespace) -> int:
    report = mapping_reports.calibration_overdue(
        args.conn, within_days=args.within_days, as_of=args.as_of
    )
    return emit_report_rows(
        args,
        report,
        report["due"],
        ["sensor_code", "chamber_code", "calibration_due_at", "days_until_due", "overdue"],
    )


def _report_drift(args: argparse.Namespace) -> int:
    report = mapping_reports.drift_report(args.conn, sensor_code=args.sensor)
    return emit_report_rows(
        args,
        report,
        report["sensors"],
        [
            "sensor_code",
            "certificates",
            "latest_result",
            "latest_drift_milli",
            "max_abs_drift_milli",
            "due_at",
        ],
    )
