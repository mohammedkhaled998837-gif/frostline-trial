"""Command group for temperature analytics: ``monitor ...``.

Every command is read-only. Window options are shared: ``--from`` and
``--to`` take ISO timestamps, ``--hours``/``--days`` look back from
``--to`` (or now), and ``--at`` pins the evaluation moment for the
current-state reports so a script can reproduce yesterday's answer.
"""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import Any

from frostline import (
    monitoring,
    monitoring_compliance,
    monitoring_excursions,
)
from frostline.command_common import emit_report_rows as _emit_rows
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.errors import ValidationError
from frostline.render import emit, print_table
from frostline.timeutil import format_ts, parse_ts, utcnow
from frostline.validation import parse_temp_milli


def _add_window(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="from_ts", help="window start, ISO timestamp")
    parser.add_argument("--to", dest="to_ts", help="window end, ISO timestamp")
    parser.add_argument("--hours", type=int, help="look back this many hours from --to/now")
    parser.add_argument("--days", type=int, help="look back this many days from --to/now")
    parser.add_argument("--at", help="evaluation moment, ISO timestamp")


def _window(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """Translate --hours/--days into an explicit since timestamp."""
    if args.hours is not None and args.days is not None:
        raise ValidationError("pass --hours or --days, not both")
    lookback = args.hours if args.hours is not None else (args.days * 24 if args.days else None)
    if lookback is None:
        return args.from_ts, args.to_ts
    if args.from_ts is not None:
        raise ValidationError("pass --from or --hours/--days, not both")
    if lookback <= 0:
        raise ValidationError("lookback must be positive")
    end = (
        parse_ts(args.to_ts, field="to")
        if args.to_ts
        else (parse_ts(args.at, field="at") if args.at else utcnow())
    )
    return format_ts(end - timedelta(hours=lookback)), args.to_ts


def _sensor_health(args: argparse.Namespace) -> int:
    since, until = _window(args)
    report = monitoring.sensor_health(
        args.conn,
        chamber_code=args.chamber,
        since=since,
        until=until,
        at=args.at,
        stuck_min_readings=args.stuck_readings,
        stuck_min_minutes=args.stuck_minutes,
        drift_threshold_milli=parse_temp_milli(args.drift_threshold, field="drift threshold"),
        drift_min_readings=args.drift_min_readings,
        silent_minutes=args.silent_minutes,
        noisy_min_readings=args.noisy_min_readings,
        noisy_stddev_milli=parse_temp_milli(args.noisy_stddev, field="noisy stddev threshold"),
        jump_threshold_milli=parse_temp_milli(args.jump_threshold, field="jump threshold"),
    )
    return _emit_rows(
        args,
        report,
        report["findings"],
        ["severity", "check", "chamber_code", "sensor_code", "message"],
    )


def _compliance(args: argparse.Namespace) -> int:
    since, until = _window(args)
    report = monitoring_compliance.chamber_compliance(
        args.conn,
        chamber_code=args.chamber,
        since=since,
        until=until,
        at=args.at,
        max_gap_minutes=args.max_gap_minutes,
        activation_energy_kj_per_mol=args.activation_energy,
    )
    return _emit_rows(
        args,
        report,
        report["chambers"],
        [
            "chamber_code",
            "kind",
            "in_band_percent",
            "coverage_percent",
            "mkt_temp",
            "excursion_count",
            "unresolved_excursion_count",
            "excursion_minutes_in_window",
            "worst_deviation",
        ],
    )


def _excursions(args: argparse.Namespace) -> int:
    since, until = _window(args)
    report = monitoring_excursions.excursion_analytics(
        args.conn, chamber_code=args.chamber, since=since, until=until, at=args.at
    )
    if args.json:
        emit(report, as_json=True)
        return 0
    emit(
        {
            "window_since": report["window"]["since"],
            "window_until": report["window"]["until"],
            "total": report["total"],
            "ongoing": report["ongoing"],
            "by_severity": report["by_severity"],
            "duration_mean_minutes": report["duration"]["mean_minutes"],
            "duration_median_minutes": report["duration"]["median_minutes"],
            "duration_p90_minutes": report["duration"]["p90_minutes"],
            "ack_median_minutes": report["time_to_acknowledge"]["median_minutes"],
            "unacknowledged": report["unacknowledged"],
            "return_median_minutes": report["time_to_return_to_range"]["median_minutes"],
        },
        as_json=False,
    )
    if report["repeat_chambers"]:
        print_table(
            ["chamber", "excursions", "total_minutes", "worst_severity"],
            [
                [row["code"], row["excursion_count"], row["total_minutes"], row["worst_severity"]]
                for row in report["repeat_chambers"]
            ],
        )
    return 0


def register(subparsers: Any) -> None:
    leaves = group(
        subparsers, "monitor", "temperature analytics: sensor health, compliance, alerts"
    )

    health = _leaf(
        leaves, "sensor-health", "stuck/drift/silent/noisy sensor detectors", _sensor_health
    )
    _add_window(health)
    health.add_argument("--chamber", help="only this chamber code")
    health.add_argument(
        "--stuck-readings",
        type=int,
        required=True,
        help="identical readings that count as stuck, from the site "
        "sensor-health policy (no default)",
    )
    health.add_argument(
        "--stuck-minutes",
        type=int,
        required=True,
        help="minutes an identical run must span, from the site sensor-health policy (no default)",
    )
    health.add_argument(
        "--drift-threshold",
        required=True,
        help="drift offset in Celsius, from the site sensor-health policy (no default)",
    )
    health.add_argument(
        "--drift-min-readings",
        type=int,
        required=True,
        help="readings needed before drift is judged, from the site "
        "sensor-health policy (no default)",
    )
    health.add_argument(
        "--silent-minutes",
        type=int,
        required=True,
        help="minutes without a reading that count as silent, from the "
        "site sensor-health policy (no default)",
    )
    health.add_argument(
        "--noisy-min-readings",
        type=int,
        required=True,
        help="readings needed before noise is judged, from the site "
        "sensor-health policy (no default)",
    )
    health.add_argument(
        "--noisy-stddev",
        required=True,
        help="stddev in Celsius that counts as noisy, from the site "
        "sensor-health policy (no default)",
    )
    health.add_argument(
        "--jump-threshold",
        required=True,
        help="consecutive jump in Celsius that counts as noisy, from "
        "the site sensor-health policy (no default)",
    )

    compliance = _leaf(leaves, "compliance", "time in band, coverage, excursions, MKT", _compliance)
    _add_window(compliance)
    compliance.add_argument("--chamber", help="only this chamber code")
    compliance.add_argument(
        "--max-gap-minutes",
        type=int,
        required=True,
        help="longest a reading is carried forward, from the site compliance policy (no default)",
    )
    compliance.add_argument(
        "--activation-energy",
        type=float,
        default=83.144,
        help="MKT activation energy kJ/mol (default: 83.144)",
    )

    excursions = _leaf(
        leaves, "excursions", "excursion duration/response/offender analytics", _excursions
    )
    _add_window(excursions)
    excursions.add_argument("--chamber", help="only this chamber code")

    escalations = _leaf(leaves, "escalations", "open excursions past escalation age", _escalations)
    escalations.add_argument("--at", help="evaluation moment, ISO timestamp")
    escalations.add_argument(
        "--minor-minutes",
        type=int,
        required=True,
        help="minor escalation age in minutes, from the site escalation policy (no default)",
    )
    escalations.add_argument(
        "--major-minutes",
        type=int,
        required=True,
        help="major escalation age in minutes, from the site escalation policy (no default)",
    )
    escalations.add_argument(
        "--critical-minutes",
        type=int,
        required=True,
        help="critical escalation age in minutes, from the site escalation policy (no default)",
    )

    alerts = _leaf(leaves, "alerts", "evaluate alert rules against current state", _alerts)
    alerts.add_argument("--rules", required=True, help="JSON file of alert rules")
    alerts.add_argument("--at", help="evaluation moment, ISO timestamp")


from frostline.monitoring_cli_alerting import (  # noqa: E402
    _alerts,
    _escalations,
)
