"""Escalation and alert-rule handlers for the ``monitor`` group.

Split from :mod:`frostline.commands_monitoring` (which owns the
window options and the remaining leaf handlers) so each module stays
reviewable. Both commands are read-only.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from frostline import monitoring_alerts, monitoring_excursions
from frostline.command_scaffold import emit_report_rows as _emit_rows
from frostline.errors import ValidationError


def _escalations(args: argparse.Namespace) -> int:
    report = monitoring_excursions.escalations(
        args.conn,
        at=args.at,
        minor_minutes=args.minor_minutes,
        major_minutes=args.major_minutes,
        critical_minutes=args.critical_minutes,
    )
    return _emit_rows(
        args,
        report,
        report["escalations"],
        [
            "level",
            "notify_role",
            "severity",
            "chamber_code",
            "sensor_code",
            "age_minutes",
            "status",
            "peak_deviation",
        ],
    )


def _alerts(args: argparse.Namespace) -> int:
    path = Path(args.rules)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read alert rules file {path}: {exc}") from exc
    rules = monitoring_alerts.load_alert_rules_json(text)
    report = monitoring_alerts.evaluate_alerts(args.conn, rules, at=args.at)
    return _emit_rows(
        args,
        report,
        report["alerts"],
        [
            "rule",
            "chamber_code",
            "sensor_code",
            "severity",
            "current_temp",
            "deviation",
            "sustained_minutes_observed",
        ],
    )
