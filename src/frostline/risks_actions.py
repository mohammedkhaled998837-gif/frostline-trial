"""Risk treatment actions: the commitments that lower residual score.

Split from :mod:`frostline.risks_treatment` at the action seam,
mirroring :mod:`frostline.risks_controls`: adding, listing, and
settling (start, complete, cancel) the treatment actions lives
here, while the status workflow gated on their state stays in
``risks_treatment``, which re-exports these names so callers keep
one import.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.incidents_common import CompletionKwargs, guarded_status_update
from frostline.risks_common import (
    ACTION_STATUSES,
    _audit,
    require_status,
    require_target_pair,
    risk_row,
)
from frostline.risks_schema import require_risks_schema
from frostline.timeutil import moment_or_now, now_ts
from frostline.validation import (
    optional_text,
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
    description: str,
    owner: str,
    due_date: str,
    target_likelihood: int | None = None,
    target_impact: int | None = None,
    actor: str | None = None,
) -> Record:
    """Add a treatment action to an assessed risk."""
    require_risks_schema(conn)
    clean_description = require_text(description, field="action description", max_length=1000)
    clean_owner = require_text(owner, field="action owner")
    clean_due = require_date(due_date, field="due date")
    clean_targets = require_target_pair(target_likelihood, target_impact)
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_status(row, ("assessed", "treating", "monitoring"), verb="gain treatment actions")
        if clean_targets[0] is not None and clean_targets[1] is not None:
            target_score = clean_targets[0] * clean_targets[1]
            if target_score >= int(row["residual_score"]):
                raise ValidationError(
                    f"target score {target_score} does not improve on the residual "
                    f"score {row['residual_score']}; a treatment action must aim lower"
                )
        moment = now_ts()
        cursor = conn.execute(
            "INSERT INTO risk_actions (risk_id, description, owner, due_date, "
            "target_likelihood, target_impact, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                row["id"],
                clean_description,
                clean_owner,
                clean_due.isoformat(),
                clean_targets[0],
                clean_targets[1],
                moment,
                moment,
            ),
        )
        action_id = int(cursor.lastrowid or 0)
        returned_to_treating = str(row["status"]) == "monitoring"
        if returned_to_treating:
            # Monitoring means actions have settled; a new open action
            # puts the risk back under treatment until it settles.
            conn.execute(
                "UPDATE risks SET status = 'treating', updated_at = ? "
                "WHERE id = ? AND status = 'monitoring'",
                (moment, row["id"]),
            )
        detail = {
            "action_id": action_id,
            "owner": clean_owner,
            "returned_to_treating": returned_to_treating,
        }
        _audit(conn, actor, "action.add", row["number"], detail)
    return get_action(conn, action_id)


def _action_row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row:
    clean_id = require_positive_int(action_id, field="action id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT a.*, r.number AS risk_number, r.status AS risk_status "
        "FROM risk_actions a JOIN risks r ON r.id = a.risk_id WHERE a.id = ?",
        (clean_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("risk action", clean_id)
    return row


def get_action(conn: sqlite3.Connection, action_id: int) -> Record:
    require_risks_schema(conn)
    return dict(_action_row(conn, action_id))


def list_actions(
    conn: sqlite3.Connection, number: str, *, status: str | None = None
) -> list[Record]:
    require_risks_schema(conn)
    row = risk_row(conn, number)
    clauses, params = status_filter(
        status, ACTION_STATUSES, field="action status", column="a.status"
    )
    rows = conn.execute(
        "SELECT a.*, r.number AS risk_number FROM risk_actions a "  # noqa: S608
        "JOIN risks r ON r.id = a.risk_id "
        f"{where_clause(['a.risk_id = ?', *clauses])} ORDER BY a.due_date, a.id",
        [row["id"], *params],
    )
    return [dict(entry) for entry in rows]


def _settle_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    verb: str,
    allowed: tuple[str, ...],
    assignments: str,
    params: tuple[object, ...],
    audit_action: str,
    detail: dict[str, Any],
    actor: str | None,
) -> Record:
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = _action_row(conn, action_id)
        if str(row["status"]) not in allowed:
            raise StateError(f"risk action {row['id']} is {row['status']}; it cannot {verb}")
        guarded_status_update(
            conn,
            f"risk action {row['id']}",
            "risk_actions",
            assignments,
            params,
            row["id"],
            allowed,
        )
        _audit(conn, actor, audit_action, row["risk_number"], {"action_id": row["id"], **detail})
    return get_action(conn, action_id)


def start_action(conn: sqlite3.Connection, action_id: int, *, actor: str | None = None) -> Record:
    return _settle_action(
        conn,
        action_id,
        verb="start",
        allowed=("open",),
        assignments="status = 'in_progress'",
        params=(),
        audit_action="action.start",
        detail={},
        actor=actor,
    )


def complete_action(
    conn: sqlite3.Connection, action_id: int, **kwargs: Unpack[CompletionKwargs]
) -> Record:
    moment = moment_or_now(kwargs.get("completed_at"), field="completed at")
    return _settle_action(
        conn,
        action_id,
        verb="complete",
        allowed=("open", "in_progress"),
        assignments="status = 'completed', completed_at = ?, completion_note = ?",
        params=(
            moment,
            optional_text(
                kwargs.get("completion_note", ""), field="completion note", max_length=2000
            ),
        ),
        audit_action="action.complete",
        detail={},
        actor=kwargs.get("actor"),
    )


def cancel_action(
    conn: sqlite3.Connection, action_id: int, *, reason: str, actor: str | None = None
) -> Record:
    clean_reason = require_text(reason, field="cancel reason", max_length=1000)
    return _settle_action(
        conn,
        action_id,
        verb="cancel",
        allowed=("open", "in_progress"),
        assignments="status = 'cancelled', cancel_reason = ?",
        params=(clean_reason,),
        audit_action="action.cancel",
        detail={"reason": clean_reason},
        actor=actor,
    )
