"""Risk controls: what the residual score credits.

Split from :mod:`frostline.risks_treatment` at the control seam
and re-exported there. A control is recorded active or planned,
never retired at birth; retiring one on a closed risk is refused
because a closed register entry is settled history.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.risks_common import (
    CONTROL_EFFECTIVENESS,
    CONTROL_KINDS,
    CONTROL_STATUSES,
    _audit,
    require_not_closed,
    risk_row,
)
from frostline.risks_schema import require_risks_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_choice, require_positive_int, require_text


def add_control(
    conn: sqlite3.Connection,
    number: str,
    *,
    description: str,
    kind: str = "preventive",
    effectiveness: str = "untested",
    status: str = "active",
    owner: str = "",
    actor: str | None = None,
) -> Record:
    """Record one control against a risk."""
    require_risks_schema(conn)
    clean_description = require_text(description, field="control description", max_length=1000)
    clean_kind = require_choice(kind, CONTROL_KINDS, field="control kind")
    clean_effectiveness = require_choice(
        effectiveness, CONTROL_EFFECTIVENESS, field="control effectiveness"
    )
    clean_status = require_choice(status, CONTROL_STATUSES, field="control status")
    if clean_status == "retired":
        raise ValidationError("a new control cannot start retired; add it active or planned")
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_not_closed(row, verb="gain controls")
        moment = now_ts()
        cursor = conn.execute(
            "INSERT INTO risk_controls (risk_id, description, kind, effectiveness, "
            "status, owner, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                clean_description,
                clean_kind,
                clean_effectiveness,
                clean_status,
                optional_text(owner, field="control owner"),
                moment,
                moment,
            ),
        )
        control_id = int(cursor.lastrowid or 0)
        detail = {"control_id": control_id, "kind": clean_kind}
        _audit(conn, actor, "control.add", row["number"], detail)
    return get_control(conn, control_id)


def _control_row(conn: sqlite3.Connection, control_id: int) -> sqlite3.Row:
    clean_id = require_positive_int(control_id, field="control id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT k.*, r.number AS risk_number, r.status AS risk_status "
        "FROM risk_controls k JOIN risks r ON r.id = k.risk_id WHERE k.id = ?",
        (clean_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("risk control", clean_id)
    return row


def get_control(conn: sqlite3.Connection, control_id: int) -> Record:
    require_risks_schema(conn)
    return dict(_control_row(conn, control_id))


def list_controls(
    conn: sqlite3.Connection, number: str, *, status: str | None = None
) -> list[Record]:
    require_risks_schema(conn)
    row = risk_row(conn, number)
    clauses = ["k.risk_id = ?"]
    params: list[object] = [row["id"]]
    if status is not None:
        clauses.append("k.status = ?")
        params.append(require_choice(status, CONTROL_STATUSES, field="control status"))
    rows = conn.execute(
        "SELECT k.*, r.number AS risk_number FROM risk_controls k "  # noqa: S608
        "JOIN risks r ON r.id = k.risk_id "
        f"WHERE {' AND '.join(clauses)} ORDER BY k.id",
        params,
    )
    return [dict(entry) for entry in rows]


def retire_control(
    conn: sqlite3.Connection, control_id: int, *, actor: str | None = None
) -> Record:
    """Retire a control; retiring twice is a no-op, not an error."""
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = _control_row(conn, control_id)
        if str(row["risk_status"]) == "closed":
            raise StateError(f"risk {row['risk_number']} is closed; its controls are settled")
        if str(row["status"]) != "retired":
            conn.execute(
                "UPDATE risk_controls SET status = 'retired', updated_at = ? WHERE id = ?",
                (now_ts(), row["id"]),
            )
            _audit(conn, actor, "control.retire", row["risk_number"], {"control_id": row["id"]})
    return get_control(conn, control_id)
