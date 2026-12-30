"""CLI leaf handlers for temperature excursions.

Split from :mod:`frostline.commands_chambers` (which owns the other
chamber leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import chambers_monitoring
from frostline.command_common import emit_result as _emit_record
from frostline.command_common import emit_rows as _emit_rows

# ---------------------------------------------------------------------------
# Excursion commands
# ---------------------------------------------------------------------------


def _excursion_list(args: argparse.Namespace) -> int:
    rows = chambers_monitoring.list_excursions(
        args.conn,
        status=args.status,
        chamber_code=args.chamber,
        sensor_code=args.sensor,
        severity=args.severity,
        ongoing_only=args.ongoing,
        limit=args.limit,
        offset=args.offset,
    )
    return _emit_rows(
        args,
        rows,
        [
            "id",
            "chamber_code",
            "sensor_code",
            "started_at",
            "ended_at",
            "direction",
            "peak_temp",
            "severity",
            "status",
        ],
    )


def _excursion_show(args: argparse.Namespace) -> int:
    return _emit_record(args, chambers_monitoring.get_excursion(args.conn, args.id))


def _excursion_ack(args: argparse.Namespace) -> int:
    record = chambers_monitoring.acknowledge_excursion(
        args.conn, args.id, actor=args.actor, note=args.note or ""
    )
    return _emit_record(args, record)


def _excursion_resolve(args: argparse.Namespace) -> int:
    record = chambers_monitoring.resolve_excursion(
        args.conn, args.id, actor=args.actor, note=args.note
    )
    return _emit_record(args, record)


def _excursion_report(args: argparse.Namespace) -> int:
    record = chambers_monitoring.excursion_report(
        args.conn,
        chamber_code=args.chamber,
        since=args.since,
        until=args.until,
        status=args.status,
    )
    return _emit_record(args, record)
