"""Nonconformances and corrective actions: failure follow-through.

An NCR records that something failed (a check, a complaint, an
auditor's finding); corrective actions assign the fix to an owner with
a due date, and an action only closes after someone other than the
person who did the work verifies it. An NCR closes only when every
action on it is closed or cancelled, so "fixed" always traces to
verified work.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.quality_common import (
    OPEN_ACTION_STATUSES,
    OPEN_NCR_STATUSES,
    fetch_one,
)
from frostline.quality_schema import require_quality_schema
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import (
    actor_name,
    require_positive_int,
    require_text,
)

_audit_action = audit.entity_recorder("quality_corrective_action", "quality.action")


def _action_row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row:
    require_positive_int(action_id, field="corrective action id")
    row = fetch_one(conn, "SELECT * FROM quality_corrective_actions WHERE id = ?", (action_id,))
    if row is None:
        raise NotFoundError("corrective action", action_id)
    return row


def add_corrective_action(
    conn: sqlite3.Connection,
    ncr_id: int,
    *,
    title: str,
    owner: str,
    due_date: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Assign one corrective action on an open or contained NCR."""
    require_quality_schema(conn)
    clean_title = require_text(title, field="action title", max_length=300)
    clean_owner = require_text(owner, field="action owner", max_length=80)
    due = parse_date(due_date, field="action due date")
    with transaction(conn):
        ncr = _ncr_row(conn, ncr_id)
        if ncr["status"] not in OPEN_NCR_STATUSES:
            raise StateError(
                f"nonconformance {ncr['number']} is {ncr['status']}; actions belong on an open one"
            )
        cursor = conn.execute(
            "INSERT INTO quality_corrective_actions (ncr_id, title, owner, due_date, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (ncr_id, clean_title, clean_owner, format_date(due), now_ts()),
        )
        action_id = int(cursor.lastrowid or 0)
        _audit_action(
            conn,
            actor,
            "add",
            action_id,
            {"ncr_id": ncr_id, "owner": clean_owner, "due_date": format_date(due)},
        )
    return row_to_dict(_action_row(conn, action_id))


def _same_person(first: str, second: str) -> bool:
    """Operator identity for separation-of-duties checks.

    Names are free text, so identity must ignore case and spacing
    runs: ``Sam Smith`` completing work and ``sam  smith`` verifying
    it is self-verification, however it is typed.
    """
    return " ".join(first.split()).casefold() == " ".join(second.split()).casefold()


def _transition_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    from_statuses: tuple[str, ...],
    updates: dict[str, object],
    action: str,
    actor: str | None,
    note: str,
    guard: Callable[[sqlite3.Row], None] | None = None,
) -> dict[str, Any]:
    with transaction(conn):
        row = _action_row(conn, action_id)
        if row["status"] not in from_statuses:
            raise StateError(
                f"corrective action {action_id} is {row['status']}; "
                f"{action} needs {' or '.join(from_statuses)}"
            )
        if guard is not None:
            guard(row)
        assignments = ", ".join(f"{column} = ?" for column in updates)
        conn.execute(
            f"UPDATE quality_corrective_actions SET {assignments} WHERE id = ?",  # noqa: S608
            (*updates.values(), action_id),
        )
        _audit_action(conn, actor, action, action_id, {"note": note})
    return row_to_dict(_action_row(conn, action_id))


def start_corrective_action(
    conn: sqlite3.Connection, action_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    require_quality_schema(conn)
    return _transition_action(
        conn,
        action_id,
        from_statuses=("open",),
        updates={"status": "in_progress"},
        action="start",
        actor=actor,
        note="",
    )


def complete_corrective_action(
    conn: sqlite3.Connection, action_id: int, *, note: str, actor: str | None = None
) -> dict[str, Any]:
    """Mark work done; the action now waits for independent verification."""
    require_quality_schema(conn)
    clean_note = require_text(note, field="completion note")
    return _transition_action(
        conn,
        action_id,
        from_statuses=("open", "in_progress"),
        updates={
            "status": "awaiting_verification",
            "completed_at": now_ts(),
            "completed_by": actor_name(actor),
            "completion_note": clean_note,
        },
        action="complete",
        actor=actor,
        note=clean_note,
    )


def verify_corrective_action(
    conn: sqlite3.Connection, action_id: int, *, note: str, actor: str | None = None
) -> dict[str, Any]:
    """Verify completed work and close the action.

    The verifier must differ from whoever completed the work when both
    are named: self-verification is exactly what HACCP audits reject.
    """
    require_quality_schema(conn)
    clean_note = require_text(note, field="verification note")
    verifier = actor_name(actor)

    def refuse_self_verification(row: sqlite3.Row) -> None:
        # Judged on the fresh row inside the transition transaction,
        # with case/spacing-insensitive identity.
        if _same_person(str(row["completed_by"]), verifier):
            raise ValidationError(
                f"corrective action {action_id} was completed by {row['completed_by']}; "
                "someone else must verify it"
            )

    return _transition_action(
        conn,
        action_id,
        from_statuses=("awaiting_verification",),
        updates={
            "status": "closed",
            "verified_at": now_ts(),
            "verified_by": verifier,
            "verification_note": clean_note,
        },
        action="verify",
        actor=actor,
        note=clean_note,
        guard=refuse_self_verification,
    )


def reject_corrective_action(
    conn: sqlite3.Connection, action_id: int, *, note: str, actor: str | None = None
) -> dict[str, Any]:
    """Send an action back to in-progress when verification fails."""
    require_quality_schema(conn)
    clean_note = require_text(note, field="rejection note")
    return _transition_action(
        conn,
        action_id,
        from_statuses=("awaiting_verification",),
        updates={"status": "in_progress", "verification_note": clean_note},
        action="reject",
        actor=actor,
        note=clean_note,
    )


def cancel_corrective_action(
    conn: sqlite3.Connection, action_id: int, *, reason: str, actor: str | None = None
) -> dict[str, Any]:
    require_quality_schema(conn)
    clean_reason = require_text(reason, field="cancellation reason")
    return _transition_action(
        conn,
        action_id,
        from_statuses=OPEN_ACTION_STATUSES,
        updates={"status": "cancelled", "completion_note": clean_reason},
        action="cancel",
        actor=actor,
        note=clean_reason,
    )


from frostline.quality_ncr_lifecycle import _audit_ncr as _audit_ncr  # noqa: E402, PLC0414
from frostline.quality_ncr_lifecycle import _ncr_row as _ncr_row  # noqa: E402, PLC0414
from frostline.quality_ncr_lifecycle import (  # noqa: E402
    close_nonconformance as close_nonconformance,  # noqa: PLC0414
)
from frostline.quality_ncr_lifecycle import (  # noqa: E402
    contain_nonconformance as contain_nonconformance,  # noqa: PLC0414
)
from frostline.quality_ncr_lifecycle import (  # noqa: E402
    get_nonconformance as get_nonconformance,  # noqa: PLC0414
)
from frostline.quality_ncr_lifecycle import (  # noqa: E402
    raise_nonconformance as raise_nonconformance,  # noqa: PLC0414
)
from frostline.quality_ncr_lifecycle import (  # noqa: E402
    void_nonconformance as void_nonconformance,  # noqa: PLC0414
)
