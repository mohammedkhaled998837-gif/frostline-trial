"""CAPA action lifecycle for incidents.

Corrective and preventive actions carry an owner and a due date.
Actions move ``open`` -> ``in_progress`` -> ``completed`` (or
``cancelled`` from either open state); the verification and
closure gate that judges them lives in
:mod:`frostline.incidents_capa`, which re-exports these names.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.incidents_common import (
    ACTION_KINDS,
    ACTION_STATUSES,
    CompletionKwargs,
    _audit,
    add_timeline,
    guarded_status_update,
    incident_row,
    require_not_terminal,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.render import row_to_dict
from frostline.timeutil import moment_or_now, now_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_date,
    require_positive_int,
    require_text,
    status_filter,
    where_clause,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack


def add_action(
    conn: sqlite3.Connection,
    number: str,
    *,
    kind: str,
    description: str,
    owner: str,
    due_date: str,
    actor: str | None = None,
) -> Record:
    """Add a corrective or preventive action with owner and due date."""
    require_incidents_schema(conn)
    clean_kind = require_choice(kind, ACTION_KINDS, field="action kind")
    clean_description = require_text(description, field="action description", max_length=1000)
    clean_owner = require_text(owner, field="action owner")
    due = require_date(due_date, field="due date")
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        require_not_terminal(row, verb="take new actions")
        if str(row["status"]) == "awaiting_verification":
            raise StateError(
                f"incident {row['number']} is awaiting verification; "
                "fail the effectiveness check before adding actions"
            )
        moment = now_ts()
        cursor = conn.execute(
            "INSERT INTO incident_actions (incident_id, kind, description, owner, "
            "due_date, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                row["id"],
                clean_kind,
                clean_description,
                clean_owner,
                due.isoformat(),
                moment,
                moment,
            ),
        )
        action_id = int(cursor.lastrowid or 0)
        add_timeline(
            conn,
            int(row["id"]),
            kind="action",
            body=f"{clean_kind.capitalize()} action #{action_id} for {clean_owner} "
            f"due {due.isoformat()}: {clean_description}",
            author=actor,
        )
        detail = {
            "action_id": action_id,
            "kind": clean_kind,
            "owner": clean_owner,
            "due_date": due.isoformat(),
        }
        _audit(conn, actor, "action.add", row["number"], detail)
    return get_action(conn, action_id)


def action_row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row:
    clean_id = require_positive_int(action_id, field="action id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT a.*, i.number AS incident_number, i.severity AS incident_severity, "
        "i.category AS incident_category, i.title AS incident_title, "
        "i.occurred_at AS incident_occurred_at "
        "FROM incident_actions a JOIN incidents i ON i.id = a.incident_id "
        "WHERE a.id = ?",
        (clean_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("incident action", clean_id)
    return row


def get_action(conn: sqlite3.Connection, action_id: int) -> Record:
    require_incidents_schema(conn)
    return row_to_dict(action_row(conn, action_id))


def list_actions(
    conn: sqlite3.Connection,
    number: str,
    *,
    status: str | None = None,
) -> list[Record]:
    require_incidents_schema(conn)
    row = incident_row(conn, number)
    clauses, params = status_filter(
        status, ACTION_STATUSES, field="action status", column="a.status"
    )
    rows = conn.execute(
        "SELECT a.*, i.number AS incident_number FROM incident_actions a "  # noqa: S608
        "JOIN incidents i ON i.id = a.incident_id "
        f"{where_clause(['a.incident_id = ?', *clauses])} ORDER BY a.due_date, a.id",
        [row["id"], *params],
    )
    return [row_to_dict(entry) for entry in rows]


def _action_transition(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    from_statuses: tuple[str, ...],
    to_status: str,
    verb: str,
    actor: str | None,
    extra_sql: str = "",
    extra_params: tuple[object, ...] = (),
    timeline_body: str,
) -> Record:
    with db_module.transaction(conn):
        row = action_row(conn, action_id)
        if str(row["status"]) not in from_statuses:
            raise StateError(f"action {row['id']} is {row['status']}; it cannot {verb}")
        guarded_status_update(
            conn,
            f"action {row['id']}",
            "incident_actions",
            f"status = ?{extra_sql}",
            (to_status, *extra_params),
            row["id"],
            from_statuses,
        )
        add_timeline(
            conn,
            int(row["incident_id"]),
            kind="action",
            body=timeline_body,
            author=actor,
        )
        _audit(conn, actor, f"action.{to_status}", row["incident_number"], {"action_id": row["id"]})
    return get_action(conn, action_id)


def start_action(conn: sqlite3.Connection, action_id: int, *, actor: str | None = None) -> Record:
    require_incidents_schema(conn)
    return _action_transition(
        conn,
        action_id,
        from_statuses=("open",),
        to_status="in_progress",
        verb="start",
        actor=actor,
        timeline_body=f"Action #{action_id} started.",
    )


def complete_action(
    conn: sqlite3.Connection, action_id: int, **kwargs: Unpack[CompletionKwargs]
) -> Record:
    require_incidents_schema(conn)
    clean_note = optional_text(
        kwargs.get("completion_note", ""), field="completion note", max_length=1000
    )
    moment = moment_or_now(kwargs.get("completed_at"), field="completed at")
    row = action_row(conn, action_id)
    if parse_ts(moment) < parse_ts(str(row["incident_occurred_at"])):
        raise ValidationError("completion time must not precede the incident")
    return _action_transition(
        conn,
        action_id,
        from_statuses=("open", "in_progress"),
        to_status="completed",
        verb="complete",
        actor=kwargs.get("actor"),
        extra_sql=", completed_at = ?, completion_note = ?",
        extra_params=(moment, clean_note),
        timeline_body=f"Action #{action_id} completed." + (f" {clean_note}" if clean_note else ""),
    )


def cancel_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    reason: str,
    actor: str | None = None,
) -> Record:
    require_incidents_schema(conn)
    clean_reason = require_text(reason, field="cancel reason", max_length=1000)
    return _action_transition(
        conn,
        action_id,
        from_statuses=("open", "in_progress"),
        to_status="cancelled",
        verb="cancel",
        actor=actor,
        extra_sql=", cancel_reason = ?",
        extra_params=(clean_reason,),
        timeline_body=f"Action #{action_id} cancelled: {clean_reason}",
    )
