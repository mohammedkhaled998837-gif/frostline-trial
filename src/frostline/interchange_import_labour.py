"""Labour handlers for snapshot import (format version 5).

Workers are keyed by code, shifts by worker plus start, tasks by
number; a task's shift is named by its worker and start, since a
shift has no operator code of its own. A departed (``left``) worker
and a finished (``done``/``cancelled``) task are terminal: an
identical re-import converges, any rewrite is refused. Shifts are
immutable history -- the service offers no edit -- so a differing
shift under an existing worker-plus-start key is refused outright,
and its pay fields (rate snapshot, standard minutes, overtime
multiplier) travel with the row rather than being recomputed from
the worker's current rate.

Validation mirrors the labour service: shift duration, break, and
overtime bounds, no overlapping shifts for one worker, task
status/stamp agreement, one in-progress task per worker, no
overlapping assigned windows, and a named shift must belong to the
assignee and cover the task window. New shifts and live task
assignments for a suspended or departed worker are refused, unless
the worker arrived in the same document (restoring a roster with
its history) or the row already exists identically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _guard_terminal,
    _int,
    _opt_int,
    _opt_timestamp,
    _reference_pair,
    _resolve_code,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.labour import (
    MAX_OVERTIME_MULTIPLIER_BPS,
    MAX_SHIFT_MINUTES,
    WORKER_STATUSES,
)
from frostline.labour_tasks import (
    MAX_PLANNED_MINUTES,
    REFERENCE_KINDS,
    TASK_KINDS,
    TASK_PRIORITIES,
    TASK_STATUSES,
)
from frostline.timeutil import minutes_between, normalize_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TASK_TERMINAL = ("done", "cancelled")
_TASK_LIVE = ("assigned", "in_progress")


def import_labour_workers(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "role", "hourly_rate_cents", "status", "note", "status_changed_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="worker code")
        status = require_choice(
            _text(row, "status", default="active"), WORKER_STATUSES, field="status"
        )
        status_changed_at = _opt_timestamp(row, "status_changed_at")
        if status != "active" and not status_changed_at:
            raise ValidationError(f"worker {code} is {status} but carries no status_changed_at")
        values = (
            require_text(_text(row, "name"), field="worker name"),
            optional_text(_text(row, "role"), field="role", max_length=80),
            require_non_negative_int(_int(row, "hourly_rate_cents"), field="hourly rate"),
            status,
            optional_text(_text(row, "note"), field="note"),
            status_changed_at,
        )
        existing_row = _existing_row(imp.conn, "labour_workers", "code", code)
        _terminal_field_upsert(
            imp,
            "labour_workers",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"worker {code}",
            terminal_statuses=("left",),
            key_field="code",
            insert_split=5,
        )

    imp._each("labour_workers", rows, handle)


def _worker_row(imp: _Importer, worker_code: str) -> Any:
    worker = _existing_row(imp.conn, "labour_workers", "code", worker_code)
    if worker is None:
        raise NotFoundError("worker", worker_code)
    return worker


def import_labour_shifts(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "ends_at",
        "break_minutes",
        "standard_minutes",
        "overtime_multiplier_bps",
        "hourly_rate_cents",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        worker_code = require_code(_text(row, "worker_code"), field="worker_code")
        worker = _worker_row(imp, worker_code)
        starts_at = normalize_ts(_text(row, "starts_at"), field="starts_at")
        ends_at = normalize_ts(_text(row, "ends_at"), field="ends_at")
        duration = minutes_between(parse_ts(starts_at), parse_ts(ends_at))
        if duration <= 0:
            raise ValidationError("shift end must be after shift start")
        if duration > MAX_SHIFT_MINUTES:
            raise ValidationError(
                f"a shift cannot exceed {MAX_SHIFT_MINUTES} minutes, got {duration}"
            )
        breaks = require_non_negative_int(_int(row, "break_minutes"), field="break minutes")
        if breaks >= duration:
            raise ValidationError(
                f"break minutes ({breaks}) must be less than the shift "
                f"duration ({duration} minutes)"
            )
        values = (
            ends_at,
            breaks,
            require_positive_int(_int(row, "standard_minutes"), field="standard minutes"),
            require_int_range(
                _int(row, "overtime_multiplier_bps"),
                field="overtime multiplier",
                minimum=10_000,
                maximum=MAX_OVERTIME_MULTIPLIER_BPS,
            ),
            require_non_negative_int(_int(row, "hourly_rate_cents"), field="hourly rate"),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM labour_shifts WHERE worker_id = ? AND starts_at = ?",
            (int(worker["id"]), starts_at),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if existing is not None and not identical and imp.on_conflict == "update":
            raise StateError(
                f"shift for worker {worker_code} at {starts_at} is "
                "recorded history; snapshot import cannot rewrite it"
            )
        if (
            str(worker["status"]) != "active"
            and not imp.was_created("labour_workers", worker_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise StateError(
                f"worker {worker_code} is {worker['status']} and cannot be given new shifts"
            )
        clash = imp.conn.execute(
            "SELECT starts_at, ends_at FROM labour_shifts "
            "WHERE worker_id = ? AND starts_at < ? AND ends_at > ? "
            "AND starts_at != ? ORDER BY starts_at LIMIT 1",
            (int(worker["id"]), ends_at, starts_at, starts_at),
        ).fetchone()
        if clash is not None and not identical:
            raise ConflictError(
                f"worker {worker_code} already has a shift from "
                f"{clash['starts_at']} to {clash['ends_at']} overlapping "
                "the imported window"
            )

        def before_update() -> None:
            if not identical:
                raise StateError(
                    f"shift for worker {worker_code} at {starts_at} is "
                    "recorded history; snapshot import cannot rewrite it"
                )

        imp.upsert(
            "labour_shifts",
            f"{worker_code}/{starts_at}",
            existing,
            insert_sql=(
                "INSERT INTO labour_shifts (worker_id, starts_at, "
                "ends_at, break_minutes, standard_minutes, "
                "overtime_multiplier_bps, hourly_rate_cents, note, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                int(worker["id"]),
                starts_at,
                *values,
                _timestamp(row, "created_at"),
            ),
            update_sql=(
                "UPDATE labour_shifts SET ends_at = ?, "
                "break_minutes = ?, standard_minutes = ?, "
                "overtime_multiplier_bps = ?, hourly_rate_cents = ?, "
                "note = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("labour_shifts", rows, handle)


def _check_task_state(
    number: str,
    *,
    status: str,
    worker_code: str,
    started_at: str,
    completed_at: str,
    actual_minutes: int | None,
) -> None:
    """Status, assignee, stamps, and actual minutes must agree."""
    if status in _TASK_LIVE or status == "done":
        if not worker_code:
            raise ValidationError(f"task {number} is {status} but has no worker")
    elif status == "open" and worker_code:
        raise ValidationError(f"task {number} is open but names worker {worker_code}")
    if status in ("open", "assigned", "cancelled") and (
        started_at or completed_at or actual_minutes is not None
    ):
        raise ValidationError(f"task {number} is {status} but carries run results")
    if status == "in_progress" and (not started_at or completed_at or actual_minutes is not None):
        raise ValidationError(f"task {number} is in_progress but its stamps disagree")
    if status == "done":
        if not started_at or not completed_at or actual_minutes is None:
            raise ValidationError(
                f"task {number} is done but is missing its start, completion, or actual minutes"
            )
        if completed_at < started_at:
            raise ValidationError(
                f"task {number} completed at {completed_at} before it started at {started_at}"
            )


def import_labour_tasks(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "kind",
        "title",
        "reference_kind",
        "reference_code",
        "planned_minutes",
        "priority",
        "status",
        "worker_id",
        "shift_id",
        "window_start",
        "window_end",
        "started_at",
        "completed_at",
        "actual_minutes",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="task number")
        status = require_choice(_text(row, "status", default="open"), TASK_STATUSES, field="status")
        reference_kind, reference_code = _reference_pair(row, REFERENCE_KINDS)
        window_start = _opt_timestamp(row, "window_start")
        window_end = _opt_timestamp(row, "window_end")
        if bool(window_start) != bool(window_end):
            raise ValidationError("window start and window end must be given together")
        if window_start and window_end <= window_start:
            raise ValidationError("task window end must be after window start")
        worker_code = _text(row, "worker_code").strip()
        worker = None
        if worker_code:
            worker_code = require_code(worker_code, field="worker_code")
            worker = _worker_row(imp, worker_code)
        shift_worker_code = _text(row, "shift_worker_code").strip()
        shift_starts_at = _opt_timestamp(row, "shift_starts_at")
        shift = None
        if bool(shift_worker_code) != bool(shift_starts_at):
            raise ValidationError("shift worker and shift start must be given together")
        if shift_worker_code:
            shift_worker_code = require_code(shift_worker_code, field="shift_worker_code")
            if worker_code and shift_worker_code != worker_code:
                raise ValidationError(
                    f"task {number} names worker {worker_code} but a "
                    f"shift of worker {shift_worker_code}"
                )
            shift_worker_id = _resolve_code(imp.conn, "labour_workers", "worker", shift_worker_code)
            shift = imp.conn.execute(
                "SELECT * FROM labour_shifts WHERE worker_id = ? AND starts_at = ?",
                (shift_worker_id, shift_starts_at),
            ).fetchone()
            if shift is None:
                raise NotFoundError("shift", f"{shift_worker_code}/{shift_starts_at}")
            if window_start and not (
                str(shift["starts_at"]) <= window_start and str(shift["ends_at"]) >= window_end
            ):
                raise ConflictError(
                    f"shift of worker {shift_worker_code} at "
                    f"{shift_starts_at} does not cover the task window "
                    f"({window_start} to {window_end})"
                )
        started_at = _opt_timestamp(row, "started_at")
        completed_at = _opt_timestamp(row, "completed_at")
        actual_raw = _opt_int(row, "actual_minutes")
        actual_minutes = (
            require_positive_int(actual_raw, field="actual minutes")
            if actual_raw is not None
            else None
        )
        _check_task_state(
            number,
            status=status,
            worker_code=worker_code,
            started_at=started_at,
            completed_at=completed_at,
            actual_minutes=actual_minutes,
        )
        values = (
            require_choice(_text(row, "kind"), TASK_KINDS, field="task kind"),
            require_text(_text(row, "title"), field="task title"),
            reference_kind,
            reference_code,
            require_int_range(
                _int(row, "planned_minutes"),
                field="planned minutes",
                minimum=1,
                maximum=MAX_PLANNED_MINUTES,
            ),
            require_choice(
                _text(row, "priority", default="normal"),
                TASK_PRIORITIES,
                field="priority",
            ),
            status,
            int(worker["id"]) if worker is not None else None,
            int(shift["id"]) if shift is not None else None,
            window_start,
            window_end,
            started_at,
            completed_at,
            actual_minutes,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "labour_tasks", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if existing is not None and not identical and imp.on_conflict == "update":
            _guard_terminal(
                existing_row,
                label=f"task {number}",
                terminal_statuses=_TASK_TERMINAL,
                fields=fields,
                incoming=values,
            )
        if (
            status in _TASK_LIVE
            and worker is not None
            and str(worker["status"]) != "active"
            and not imp.was_created("labour_workers", worker_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise StateError(
                f"worker {worker_code} is {worker['status']} and cannot be assigned tasks"
            )
        if worker is not None and not identical:
            _check_task_clashes(
                imp,
                number=number,
                status=status,
                worker_id=int(worker["id"]),
                worker_code=worker_code,
                window_start=window_start,
                window_end=window_end,
            )
        _terminal_field_upsert(
            imp,
            "labour_tasks",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"task {number}",
            terminal_statuses=_TASK_TERMINAL,
            key_field="number",
        )

    imp._each("labour_tasks", rows, handle)


def _check_task_clashes(
    imp: _Importer,
    *,
    number: str,
    status: str,
    worker_id: int,
    worker_code: str,
    window_start: str,
    window_end: str,
) -> None:
    """One in-progress task and no overlapping live windows per worker."""
    if status == "in_progress":
        running = imp.conn.execute(
            "SELECT number FROM labour_tasks WHERE worker_id = ? "
            "AND status = 'in_progress' AND number != ? LIMIT 1",
            (worker_id, number),
        ).fetchone()
        if running is not None:
            raise ConflictError(
                f"worker {worker_code} already has task {running['number']} in progress"
            )
    if status in _TASK_LIVE and window_start:
        clash = imp.conn.execute(
            "SELECT number, window_start, window_end FROM labour_tasks "
            "WHERE worker_id = ? AND number != ? "
            "AND status IN ('assigned', 'in_progress') "
            "AND window_start != '' AND window_start < ? "
            "AND window_end > ? ORDER BY window_start LIMIT 1",
            (worker_id, number, window_end, window_start),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"worker {worker_code} already has task "
                f"{clash['number']} windowed {clash['window_start']} "
                f"to {clash['window_end']} overlapping task {number}"
            )
