"""Scheduling handlers for snapshot import (format version 12).

Patterns are keyed by code and their days by pattern and day
index; assignments by worker, pattern, and anchor date; leave
and swap requests by number; roster entries by worker, work
date, and start (consumed one-for-one, since a cancelled entry
and its replacement can share the slot); leave policies by
worker and kind; balance-ledger rows consumed one-for-one as
append-only history; coverage requirements by role, weekday,
and start minute. A retired pattern is terminal: an identical
re-import converges, any rewrite is refused, new days cannot
land under a pre-existing retired pattern, and it takes no new
assignments. Validation mirrors the scheduling service.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _check_retired,
    _child_upsert,
    _consumed_existing,
    _date,
    _existing_row,
    _field_upsert,
    _int,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _resolve_code,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.scheduling_balances import LEAVE_KINDS, MAX_ACCRUAL_MINUTES
from frostline.scheduling_common import (
    ASSIGNMENT_STATUSES,
    DAY_KINDS,
    ENTRY_STATUSES,
    MAX_CYCLE_DAYS,
    MAX_DURATION_MINUTES,
    PATTERN_STATUSES,
)
from frostline.scheduling_requests import MAX_LEAVE_MINUTES
from frostline.scheduling_swaps import REQUEST_STATUSES
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_LEDGER_KINDS = ("accrual", "usage", "adjustment", "reversal")
_MAX_MINUTES = MAX_ACCRUAL_MINUTES


def _worker_id(imp: _Importer, row: dict[str, Any], field: str = "worker_code") -> int:
    code = require_code(_text(row, field), field="worker code")
    return _resolve_code(imp.conn, "labour_workers", "worker", code)


def _leave_id(
    imp: _Importer, row: dict[str, Any], worker_id: int, *, mismatch: str, kind: str | None = None
) -> int | None:
    """Resolve an optional leave link, refusing another worker's leave."""
    leave_number = _text(row, "leave_number").strip()
    if not leave_number:
        return None
    leave = _parent_row(
        imp.conn,
        "scheduling_leave_requests",
        "number",
        require_code(leave_number, field="leave number"),
        "leave request",
    )
    if int(leave["worker_id"]) != worker_id or (kind is not None and str(leave["kind"]) != kind):
        raise ValidationError(mismatch.format(leave_number=leave_number))
    return int(leave["id"])


def _pattern(imp: _Importer, row: dict[str, Any]) -> Any:
    code = require_code(_text(row, "pattern_code"), field="pattern code")
    return _parent_row(imp.conn, "scheduling_patterns", "code", code, "scheduling pattern")


def _range(value: int, field: str, low: int, high: int) -> int:
    if not low <= value <= high:
        raise ValidationError(f"{field} must be between {low} and {high}, got {value}")
    return value


def _decision(row: dict[str, Any], status: str, label: str) -> tuple[str, str, str]:
    decided_by = optional_text(_text(row, "decided_by"), field="decided by")
    decided_at = _opt_timestamp(row, "decided_at")
    decision_reason = optional_text(
        _text(row, "decision_reason"), field="decision reason", max_length=1000
    )
    if (status == "pending") == bool(decided_at):
        raise ValidationError(f"{label} is {status} but its decided stamp disagrees")
    return decided_by, decided_at, decision_reason


def import_scheduling_patterns(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "cycle_days", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="pattern code")
        status = require_choice(
            _text(row, "status", default="active"), PATTERN_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"pattern {code}", status, retired_at)
        values = (
            require_text(_text(row, "name"), field="name"),
            _range(_int(row, "cycle_days"), "cycle days", 1, MAX_CYCLE_DAYS),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "scheduling_patterns", "code", code)
        _terminal_field_upsert(
            imp,
            "scheduling_patterns",
            code,
            existing_row,
            table="scheduling_patterns",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            insert_suffix=("created_at",),
            insert_values=(code, *values, _timestamp(row, "created_at")),
            label=f"pattern {code}",
            terminal_statuses=("retired",),
            guard_fields=(*fields, "created_at"),
            guard_values=(*values, _timestamp(row, "created_at")),
        )

    imp._each("scheduling_patterns", rows, handle)


def import_scheduling_pattern_days(imp: _Importer, rows: list[Any]) -> None:
    fields = ("kind", "start_minute", "duration_minutes", "break_minutes", "role")

    def handle(row: dict[str, Any]) -> None:
        pattern = _pattern(imp, row)
        day_index = _range(_int(row, "day_index"), "day index", 0, MAX_CYCLE_DAYS - 1)
        if day_index >= int(pattern["cycle_days"]):
            raise ValidationError(
                f"day index {day_index} is outside pattern {pattern['code']} "
                f"cycle of {pattern['cycle_days']} days"
            )
        kind = require_choice(_text(row, "kind"), DAY_KINDS, field="kind")
        start = _range(_int(row, "start_minute"), "start minute", 0, 1439)
        duration = _range(
            _int(row, "duration_minutes"), "duration minutes", 0, MAX_DURATION_MINUTES
        )
        break_minutes = _range(_int(row, "break_minutes"), "break minutes", 0, MAX_DURATION_MINUTES)
        role = optional_text(_text(row, "role"), field="role")
        if kind == "rest" and (start or duration or break_minutes or role):
            raise ValidationError("a rest day carries no start, duration, break, or role")
        if kind == "work" and (not duration or break_minutes >= duration):
            raise ValidationError("a work day needs a duration longer than its break")
        values = (kind, start, duration, break_minutes, role)
        existing_row = imp.conn.execute(
            "SELECT * FROM scheduling_pattern_days WHERE pattern_id = ? AND day_index = ?",
            (int(pattern["id"]), day_index),
        ).fetchone()
        _child_upsert(
            imp,
            "scheduling_pattern_days",
            f"{pattern['code']}/{day_index}",
            existing_row,
            parent=(
                "scheduling_patterns",
                str(pattern["code"]),
                str(pattern["status"]),
                ("retired",),
                f"pattern {pattern['code']} is retired",
            ),
            table="scheduling_pattern_days",
            fields=fields,
            values=values,
            insert_prefix=("pattern_id", "day_index"),
            insert_values=(int(pattern["id"]), day_index, *values),
        )

    imp._each("scheduling_pattern_days", rows, handle)


def import_scheduling_assignments(imp: _Importer, rows: list[Any]) -> None:
    fields = ("ends_on", "status", "note", "ended_at", "ended_reason")

    def handle(row: dict[str, Any]) -> None:
        worker_id = _worker_id(imp, row)
        pattern = _pattern(imp, row)
        starts_on = _date(row, "starts_on")
        ends_on = _opt_date(row, "ends_on")
        if ends_on and ends_on < starts_on:
            raise ValidationError("assignment ends before it starts")
        status = require_choice(
            _text(row, "status", default="active"), ASSIGNMENT_STATUSES, field="status"
        )
        ended_at = _opt_timestamp(row, "ended_at")
        if (status == "ended") != bool(ended_at):
            raise ValidationError(f"assignment is {status} but its ended stamp disagrees")
        values = (
            ends_on,
            status,
            optional_text(_text(row, "note"), field="note"),
            ended_at,
            optional_text(_text(row, "ended_reason"), field="ended reason", max_length=1000),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM scheduling_assignments WHERE worker_id = ? "
            "AND pattern_id = ? AND starts_on = ?",
            (worker_id, int(pattern["id"]), starts_on),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        if (
            existing is None
            and str(pattern["status"]) == "retired"
            and not imp.was_created("scheduling_patterns", str(pattern["code"]))
        ):
            raise StateError(f"pattern {pattern['code']} is retired and takes no new assignments")
        _field_upsert(
            imp,
            "scheduling_assignments",
            f"{row.get('worker_code')}/{pattern['code']}@{starts_on}",
            existing,
            table="scheduling_assignments",
            fields=fields,
            values=values,
            insert_prefix=("worker_id", "pattern_id", "starts_on"),
            insert_suffix=("created_at",),
            insert_values=(
                worker_id,
                int(pattern["id"]),
                starts_on,
                *values,
                _timestamp(row, "created_at"),
            ),
        )

    imp._each("scheduling_assignments", rows, handle)


def import_scheduling_leave_requests(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "worker_id",
        "kind",
        "starts_on",
        "ends_on",
        "minutes",
        "status",
        "reason",
        "decided_by",
        "decided_at",
        "decision_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="leave number")
        starts_on = _date(row, "starts_on")
        ends_on = _date(row, "ends_on")
        if ends_on < starts_on:
            raise ValidationError(f"leave {number} ends before it starts")
        status = require_choice(
            _text(row, "status", default="pending"), REQUEST_STATUSES, field="status"
        )
        decided_by, decided_at, decision_reason = _decision(row, status, f"leave {number}")
        values = (
            _worker_id(imp, row),
            require_choice(_text(row, "kind"), LEAVE_KINDS, field="leave kind"),
            starts_on,
            ends_on,
            _range(_int(row, "minutes"), "minutes", 1, MAX_LEAVE_MINUTES),
            status,
            optional_text(_text(row, "reason"), field="reason", max_length=1000),
            decided_by,
            decided_at,
            decision_reason,
        )
        existing_row = _existing_row(imp.conn, "scheduling_leave_requests", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        _field_upsert(
            imp,
            "scheduling_leave_requests",
            number,
            existing,
            table="scheduling_leave_requests",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            insert_suffix=("created_at",),
            insert_values=(number, *values, _timestamp(row, "created_at")),
        )

    imp._each("scheduling_leave_requests", rows, handle)


def _assignment_id(imp: _Importer, row: dict[str, Any], worker_id: int) -> int | None:
    pattern_code = _text(row, "assignment_pattern_code").strip()
    starts_on = _text(row, "assignment_starts_on").strip()
    if bool(pattern_code) != bool(starts_on):
        raise ValidationError("assignment pattern and anchor date must be given together")
    if not pattern_code:
        return None
    pattern = _parent_row(
        imp.conn,
        "scheduling_patterns",
        "code",
        require_code(pattern_code, field="pattern code"),
        "scheduling pattern",
    )
    found = imp.conn.execute(
        "SELECT id FROM scheduling_assignments WHERE worker_id = ? "
        "AND pattern_id = ? AND starts_on = ?",
        (worker_id, int(pattern["id"]), _date(row, "assignment_starts_on")),
    ).fetchone()
    if found is None:
        raise ValidationError(
            f"assignment {pattern_code}@{starts_on} for this worker does not exist"
        )
    return int(found["id"])


def import_scheduling_roster_entries(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "assignment_id",
        "ends_at",
        "break_minutes",
        "role",
        "status",
        "leave_request_id",
        "note",
        "cancelled_at",
        "cancelled_reason",
    )
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        worker_id = _worker_id(imp, row)
        work_date = _date(row, "work_date")
        starts_at = _timestamp(row, "starts_at")
        ends_at = _timestamp(row, "ends_at")
        if ends_at <= starts_at:
            raise ValidationError("roster entry ends at or before it starts")
        status = require_choice(
            _text(row, "status", default="scheduled"), ENTRY_STATUSES, field="status"
        )
        leave_id = _leave_id(
            imp, row, worker_id, mismatch="leave {leave_number} belongs to another worker"
        )
        if (status == "leave") != (leave_id is not None):
            raise ValidationError(f"roster entry is {status} but its leave link disagrees")
        cancelled_at = _opt_timestamp(row, "cancelled_at")
        if (status == "cancelled") != bool(cancelled_at):
            raise ValidationError(f"roster entry is {status} but its cancelled stamp disagrees")
        values = (
            _assignment_id(imp, row, worker_id),
            ends_at,
            _range(_int(row, "break_minutes"), "break minutes", 0, MAX_DURATION_MINUTES),
            optional_text(_text(row, "role"), field="role"),
            status,
            leave_id,
            optional_text(_text(row, "note"), field="note"),
            cancelled_at,
            optional_text(
                _text(row, "cancelled_reason"), field="cancelled reason", max_length=1000
            ),
        )
        candidates = imp.conn.execute(
            "SELECT * FROM scheduling_roster_entries WHERE worker_id = ? "
            "AND work_date = ? AND starts_at = ? ORDER BY id",
            (worker_id, work_date, starts_at),
        ).fetchall()
        key = (worker_id, work_date, starts_at)
        # An identical slot occupant is the row this document
        # means; otherwise consume candidates in order.
        identical = [c for c in candidates if values == tuple(c[field] for field in fields)]
        existing_row = _consumed_existing(consumed, key, identical or list(candidates))
        existing = int(existing_row["id"]) if existing_row is not None else None
        _field_upsert(
            imp,
            "scheduling_roster_entries",
            f"{row.get('worker_code')}/{work_date}@{starts_at}",
            existing,
            table="scheduling_roster_entries",
            fields=fields,
            values=values,
            insert_prefix=("worker_id", "work_date", "starts_at"),
            insert_suffix=("created_at",),
            insert_values=(
                worker_id,
                work_date,
                starts_at,
                *values,
                _timestamp(row, "created_at"),
            ),
        )

    imp._each("scheduling_roster_entries", rows, handle)


def _entry_id(imp: _Importer, row: dict[str, Any], prefix: str) -> int:
    worker_id = _worker_id(imp, row, f"{prefix}_worker_code")
    found = imp.conn.execute(
        "SELECT id FROM scheduling_roster_entries WHERE worker_id = ? "
        "AND work_date = ? AND starts_at = ? AND ends_at = ? ORDER BY id",
        (
            worker_id,
            _date(row, f"{prefix}_work_date"),
            _timestamp(row, f"{prefix}_starts_at"),
            _timestamp(row, f"{prefix}_ends_at"),
        ),
    ).fetchone()
    if found is None:
        raise ValidationError(f"{prefix} roster entry does not exist")
    return int(found["id"])


def import_scheduling_swap_requests(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "entry_id",
        "other_entry_id",
        "status",
        "reason",
        "decided_by",
        "decided_at",
        "decision_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="swap number")
        entry_id = _entry_id(imp, row, "entry")
        other_id = _entry_id(imp, row, "other")
        if entry_id == other_id:
            raise ValidationError(f"swap {number} names the same entry twice")
        status = require_choice(
            _text(row, "status", default="pending"), REQUEST_STATUSES, field="status"
        )
        decided_by, decided_at, decision_reason = _decision(row, status, f"swap {number}")
        values = (
            entry_id,
            other_id,
            status,
            optional_text(_text(row, "reason"), field="reason", max_length=1000),
            decided_by,
            decided_at,
            decision_reason,
        )
        existing_row = _existing_row(imp.conn, "scheduling_swap_requests", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        _field_upsert(
            imp,
            "scheduling_swap_requests",
            number,
            existing,
            table="scheduling_swap_requests",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            insert_suffix=("created_at",),
            insert_values=(number, *values, _timestamp(row, "created_at")),
        )

    imp._each("scheduling_swap_requests", rows, handle)
