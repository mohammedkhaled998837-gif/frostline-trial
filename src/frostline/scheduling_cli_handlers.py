"""Leaf handlers and table columns for the scheduling CLI group.

Split from :mod:`frostline.commands_scheduling` (which owns argument
registration) so each module stays reviewable. The handlers and
columns are re-exported from ``commands_scheduling`` so existing
imports are unchanged.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import scheduling, scheduling_requests
from frostline.command_common import (
    document_handler,
    emit_document,
    emit_result,
    list_handler,
    result_handler,
)
from frostline.errors import ValidationError
from frostline.scheduling_cli_leave import parse_clock

PATTERN_COLUMNS = ["code", "name", "cycle_days", "work_days_per_cycle", "status"]
DAY_COLUMNS = ["day_index", "kind", "start_minute", "duration_minutes", "break_minutes", "role"]
ASSIGNMENT_COLUMNS = ["id", "worker_code", "pattern_code", "starts_on", "ends_on", "status"]
ENTRY_COLUMNS = [
    "id",
    "worker_code",
    "work_date",
    "starts_at",
    "ends_at",
    "role",
    "status",
]
SWAP_COLUMNS = ["number", "status", "reason", "decided_by", "created_at"]


def _parse_day(spec: str) -> dict[str, Any]:
    """Parse one ``--day`` value into a pattern-day mapping."""
    cleaned = spec.strip()
    if cleaned.lower() == "rest":
        return {"kind": "rest"}
    parts = cleaned.split(":")
    # work:HH:MM:DURATION[:BREAK[:ROLE]] splits into 4-6 pieces.
    if not 4 <= len(parts) <= 6 or parts[0].lower() != "work":
        raise ValidationError(
            f"pattern day must be 'rest' or 'work:HH:MM:DURATION[:BREAK[:ROLE]]', got {spec!r}"
        )
    start = parse_clock(f"{parts[1]}:{parts[2]}", field="pattern day start")
    for value in (parts[3], parts[4] if len(parts) > 4 else ""):
        if value and not (value.isascii() and value.isdigit() and len(value) <= 10):
            raise ValidationError(
                f"pattern day duration and break must be whole minutes, got {spec!r}"
            )
    duration = int(parts[3]) if parts[3] else 0
    breaks = int(parts[4]) if len(parts) > 4 and parts[4] else 0
    return {
        "kind": "work",
        "start_minute": start,
        "duration_minutes": duration,
        "break_minutes": breaks,
        "role": parts[5] if len(parts) > 5 else "",
    }


def _pattern_create(args: argparse.Namespace) -> int:
    return emit_document(
        args,
        scheduling.create_pattern(
            args.conn,
            code=args.code,
            name=args.name,
            days=[_parse_day(spec) for spec in args.day],
            note=args.note,
            actor=args.actor,
        ),
        exclude=("days",),
        sections=(("Cycle days", "days", DAY_COLUMNS),),
    )


_pattern_list = list_handler(
    scheduling.list_patterns, PATTERN_COLUMNS, [("status", "status"), ("limit", "limit")]
)
_pattern_show = document_handler(
    scheduling.get_pattern,
    positional=("code",),
    exclude=("days",),
    sections=(("Cycle days", "days", DAY_COLUMNS),),
)
_pattern_retire = result_handler(scheduling.retire_pattern, positional=("code",))
_assign_create = result_handler(
    scheduling.assign_pattern,
    [("starts_on", "period_from"), ("ends_on", "period_to"), ("note", "note")],
    positional=("worker", "pattern"),
)
_assign_list = list_handler(
    scheduling.list_assignments,
    ASSIGNMENT_COLUMNS,
    [("worker_code", "worker"), ("status", "status"), ("limit", "limit")],
)
_assign_end = result_handler(
    scheduling.end_assignment, [("reason", "reason")], positional=("assignment_id",)
)


_roster_generate = document_handler(
    scheduling.generate_roster,
    [("period_start", "period_from"), ("period_end", "period_to")],
    positional=("assignment_id",),
    actor=True,
    exclude=("entries", "conflicts"),
    sections=(
        ("Created entries", "entries", ENTRY_COLUMNS),
        ("Conflicts", "conflicts", ["work_date", "clashing_entry_id"]),
    ),
)


def _roster_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        scheduling.add_roster_entry(
            args.conn,
            args.worker,
            work_date=args.date,
            start_minute=parse_clock(args.start, field="start"),
            duration_minutes=args.duration,
            break_minutes=args.break_minutes,
            role=args.role,
            note=args.note,
            actor=args.actor,
        ),
    )


_roster_list = list_handler(
    scheduling.list_roster_entries,
    ENTRY_COLUMNS,
    [
        ("worker_code", "worker"),
        ("status", "status"),
        ("since", "since"),
        ("until", "until"),
        ("limit", "limit"),
    ],
)
_roster_show = result_handler(scheduling.get_roster_entry, positional=("entry_id",), actor=False)
_roster_cancel = result_handler(
    scheduling.cancel_roster_entry, [("reason", "reason")], positional=("entry_id",)
)
_swap_request = result_handler(
    scheduling_requests.request_swap,
    [("reason", "reason")],
    positional=("entry_id", "other_entry_id"),
)
_swap_list = list_handler(
    scheduling_requests.list_swap_requests,
    SWAP_COLUMNS,
    [("status", "status"), ("limit", "limit")],
)
_swap_show = result_handler(
    scheduling_requests.get_swap_request, positional=("number",), actor=False
)
_swap_approve = result_handler(
    scheduling_requests.approve_swap,
    [("decided_by", "by"), ("reason", "reason")],
    positional=("number",),
)
_swap_reject = result_handler(
    scheduling_requests.reject_swap,
    [("decided_by", "by"), ("reason", "reason")],
    positional=("number",),
)
_swap_cancel = result_handler(
    scheduling_requests.cancel_swap, [("reason", "reason")], positional=("number",)
)
