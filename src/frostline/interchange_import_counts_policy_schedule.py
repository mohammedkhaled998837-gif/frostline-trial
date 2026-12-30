"""Count schedule item handlers for snapshot import (format version 8).

Split from :mod:`frostline.interchange_import_counts_policy`:
schedule items are keyed by policy, location, and due date, and land
after the policies they sit under. Schedule items cannot be added or
changed under a pre-existing retired policy (restoring finished
history into a fresh database still works, because the policy
arrives in the same document). ``interchange_import_counts_policy``
re-exports these names so existing callers keep one import path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.count_policies import ABC_CLASSES, SCHEDULE_STATUSES
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _existing_row,
    _guard_child,
    _int,
    _opt_timestamp,
    _parent_row,
    _resolve_code,
    _terminal_stamped_upsert,
    _text,
)
from frostline.validation import require_choice, require_code, require_non_negative_int

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _resolve_count(
    imp: _Importer, location_id: int, location_code: str, row: dict[str, Any]
) -> int | None:
    """The satisfying count, named operationally; counts pre-exist."""
    started_at = _opt_timestamp(row, "count_started_at")
    completed_at = _opt_timestamp(row, "count_completed_at")
    counted_by = _text(row, "counted_by")
    if not started_at:
        if completed_at or counted_by:
            raise ValidationError("count stamps given without a count start")
        return None
    found = imp.conn.execute(
        "SELECT id, status, completed_at, counted_by FROM counts "
        "WHERE location_id = ? AND started_at = ?",
        (location_id, started_at),
    ).fetchall()
    for candidate in found:
        if (
            str(candidate["status"]) == "completed"
            and str(candidate["completed_at"]) == completed_at
            and str(candidate["counted_by"]) == counted_by
        ):
            return int(candidate["id"])
    raise NotFoundError(
        "count", f"{location_code} started {started_at} (completed counts pre-exist)"
    )


def import_count_schedule_items(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "abc_class",
        "velocity_units",
        "last_counted_at",
        "status",
        "labour_task_id",
        "count_id",
        "completed_at",
    )

    def handle(row: dict[str, Any]) -> None:
        policy_code = require_code(_text(row, "policy_code"), field="policy_code")
        policy = _parent_row(imp.conn, "count_policies", "code", policy_code, "count policy")
        location_code = require_code(_text(row, "location_code"), field="location_code")
        location_id = _resolve_code(imp.conn, "locations", "location", location_code)
        due_date = _date(row, "due_date")
        label = f"schedule item {policy_code}/{location_code} due {due_date}"
        status = require_choice(
            _text(row, "status", default="scheduled"), SCHEDULE_STATUSES, field="status"
        )
        if str(policy["status"]) == "draft":
            raise ValidationError(f"{label} sits under draft policy {policy_code}")
        if str(policy["status"]) == "retired" and status in ("scheduled", "task_created"):
            raise ValidationError(f"{label} is still open under retired policy {policy_code}")
        velocity = require_non_negative_int(_int(row, "velocity_units"), field="velocity units")
        abc_class = _text(row, "abc_class").strip().upper()
        if abc_class not in ABC_CLASSES:
            raise ValidationError(f"abc_class must be one of: A, B, C; got {abc_class!r}")
        judged = (
            "A"
            if velocity >= int(policy["a_min_velocity_units"])
            else "B"
            if velocity >= int(policy["b_min_velocity_units"])
            else "C"
        )
        if abc_class != judged:
            raise ValidationError(
                f"{label} is class {abc_class} but velocity {velocity} "
                f"judges {judged} under policy {policy_code}"
            )
        task_number = _text(row, "labour_task_number").strip()
        labour_task_id: int | None = None
        if task_number:
            labour_task_id = _existing_task(imp, task_number)
        if status == "task_created" and labour_task_id is None:
            raise ValidationError(f"{label} is task_created but names no labour task")
        count_id = _resolve_count(imp, location_id, location_code, row)
        completed_at = _opt_timestamp(row, "completed_at")
        if status == "completed" and (count_id is None or not completed_at):
            raise ValidationError(f"{label} is completed but names no satisfying count")
        if status != "completed" and (count_id is not None or completed_at):
            raise ValidationError(f"{label} is {status} but carries a satisfying count")
        values = (
            abc_class,
            velocity,
            _opt_timestamp(row, "last_counted_at"),
            status,
            labour_task_id,
            count_id,
            completed_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM count_schedule_items "
            "WHERE policy_id = ? AND location_id = ? AND due_date = ?",
            (int(policy["id"]), location_id, due_date),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_child(
            imp,
            parent_entity="count_policies",
            parent_key=policy_code,
            parent_status=str(policy["status"]),
            terminal_statuses=("retired",),
            label=f"count policy {policy_code} is retired",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        if status in ("scheduled", "task_created"):
            clash = imp.conn.execute(
                "SELECT due_date FROM count_schedule_items "
                "WHERE policy_id = ? AND location_id = ? "
                "AND status IN ('scheduled', 'task_created') AND id <> ?",
                (
                    int(policy["id"]),
                    location_id,
                    existing if existing is not None else -1,
                ),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"{label} would leave two open items for "
                    f"{location_code} under policy {policy_code}"
                )
        _terminal_stamped_upsert(
            imp,
            "count_schedule_items",
            f"{policy_code}/{location_code}/{due_date}",
            existing_row,
            row=row,
            table="count_schedule_items",
            fields=fields,
            values=values,
            insert_prefix=("policy_id", "location_id", "due_date"),
            prefix_values=(int(policy["id"]), location_id, due_date),
            label=label,
            terminal_statuses=("completed", "cancelled"),
        )

    imp._each("count_schedule_items", rows, handle)


def _existing_task(imp: _Importer, number: str) -> int:
    task = _existing_row(imp.conn, "labour_tasks", "number", number)
    if task is None:
        raise NotFoundError("labour task", number)
    return int(task["id"])
