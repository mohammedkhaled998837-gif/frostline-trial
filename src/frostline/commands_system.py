"""System commands: health, metrics, and logging controls.

These are the supervisor's commands. ``health`` gives a one-line
verdict with a meaningful exit code for container healthchecks and
cron; ``metrics`` emits warehouse KPIs as a table, JSON, or
Prometheus text for a scraper; ``log`` shows and exercises the
logging configuration without touching warehouse data.
"""

from __future__ import annotations

import argparse
import logging
from typing import Any

from frostline import observability
from frostline.command_common import group, leaf
from frostline.observability_metrics import (
    collect_metrics,
    metrics_payload,
    render_prometheus,
)
from frostline.render import emit, print_table


def _health(args: argparse.Namespace) -> int:
    result = observability.health_check(args.conn, db_path=args.db)
    if args.json:
        emit(result, as_json=True)
    else:
        print(f"status: {result['status']}  (frostline {result['version']})")
        print_table(
            ["check", "status", "detail"],
            [[c["name"], c["status"], c["detail"]] for c in result["checks"]],
        )
    if args.exit_on == "down":
        # Container healthchecks usually want "degraded" to stay
        # healthy-but-noticed rather than restarting the service.
        return 2 if result["status"] == "down" else 0
    return observability.health_exit_code(result["status"])


def _metrics(args: argparse.Namespace) -> int:
    output_format = "json" if args.json else args.format
    if output_format == "prometheus":
        print(render_prometheus(collect_metrics(args.conn)), end="")
    elif output_format == "json":
        emit(metrics_payload(args.conn), as_json=True)
    else:
        rows: list[list[object]] = []
        for metric in collect_metrics(args.conn):
            for sample in metric.samples:
                labels = ",".join(f"{key}={value}" for key, value in sorted(sample.labels.items()))
                value: object = (
                    int(sample.value) if float(sample.value).is_integer() else sample.value
                )
                rows.append([metric.name, labels, value])
        print_table(["metric", "labels", "value"], rows)
    return 0


def _log_config(args: argparse.Namespace) -> int:
    config = observability.resolve_log_config(
        level=getattr(args, "log_level", None),
        format=getattr(args, "log_format", None),
        file=getattr(args, "log_file", None),
    )
    payload = config.as_dict()
    if args.json:
        emit(payload, as_json=True)
    else:
        emit(payload, as_json=False)
        if not config.enabled:
            print(
                "\nLogging is off. Set FROSTLINE_LOG_LEVEL (or pass --log-level) "
                "to enable it; FROSTLINE_LOG_FORMAT=json gives JSON lines and "
                "FROSTLINE_LOG_FILE redirects to a file."
            )
    return 0


def _log_emit(args: argparse.Namespace) -> int:
    config = observability.configure_logging(
        level=args.level,
        format=getattr(args, "log_format", None),
        file=getattr(args, "log_file", None),
        force=True,
    )
    logger = observability.get_logger("system")
    with observability.bind_context(actor=args.actor, command="log emit"):
        observability.log_event(
            logger,
            getattr(logging, config.level),
            args.message,
            source="log-emit",
        )
    if args.json:
        emit({"emitted": True, "level": config.level, "format": config.format}, as_json=True)
    return 0


def register(subparsers: Any) -> None:
    health = leaf(
        subparsers,
        "health",
        "Health verdict for supervisors (exit 0 ok, 1 degraded, 2 down)",
        _health,
    )
    health.add_argument(
        "--exit-on",
        choices=("degraded", "down"),
        default="degraded",
        help="least severe status that fails the command "
        "(default: degraded; containers often use down)",
    )

    metrics = leaf(
        subparsers,
        "metrics",
        "Warehouse KPI metrics (table, JSON, or Prometheus text)",
        _metrics,
    )
    metrics.add_argument(
        "--format",
        choices=("table", "json", "prometheus"),
        default="table",
        help="output format (default: table; --json also selects JSON)",
    )

    log_sub = group(subparsers, "log", "Logging configuration and test records")
    leaf(log_sub, "config", "Show the effective logging configuration", _log_config)
    emit_parser = leaf(log_sub, "emit", "Emit one test log record to verify the setup", _log_emit)
    emit_parser.add_argument(
        "--level",
        choices=observability.LOG_LEVELS,
        default="INFO",
        help="level of the test record (default: INFO)",
    )
    emit_parser.add_argument(
        "--message",
        default="frostline log test record",
        help="message text for the test record",
    )
