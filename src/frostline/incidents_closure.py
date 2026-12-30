"""Terminal CAPA transitions for incidents: close and cancel.

Split out of :mod:`frostline.incidents_capa` for size; re-exported
there so callers see one CAPA module. Closing is the only way out
after a passed effectiveness check, and cancelling an open or
investigating incident cancels its open actions with it.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError
from frostline.incidents_actions import list_actions
from frostline.incidents_common import (
    _audit,
    guarded_incident_update,
    incident_dict,
    incident_row,
    status_timeline,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_text

__all__ = ["cancel_incident", "close_incident"]


def _full(conn: sqlite3.Connection, number: str) -> Record:
    row = incident_row(conn, number)
    record = incident_dict(row)
    record["actions"] = list_actions(conn, str(row["number"]))
    return record


def close_incident(
    conn: sqlite3.Connection,
    number: str,
    *,
    closure_note: str = "",
    actor: str | None = None,
) -> Record:
    """Close after a passed effectiveness check; the only way out."""
    require_incidents_schema(conn)
    clean_note = optional_text(closure_note, field="closure note", max_length=1000)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) != "awaiting_verification":
            raise StateError(
                f"incident {row['number']} is {row['status']}; only an incident "
                "awaiting verification can close"
            )
        if str(row["effectiveness_result"]) != "pass":
            raise StateError(
                f"incident {row['number']} has no passed effectiveness check; it cannot close yet"
            )
        moment = now_ts()
        guarded_incident_update(
            conn,
            row,
            "UPDATE incidents SET status = 'closed', closed_at = ?, "
            "closure_note = ?, updated_at = ? "
            "WHERE id = ? AND status = 'awaiting_verification' "
            "AND effectiveness_result = 'pass'",
            (moment, clean_note, moment, row["id"]),
        )
        status_timeline(
            conn, row, "Incident closed." + (f" {clean_note}" if clean_note else ""), actor
        )
        _audit(conn, actor, "close", str(row["number"]), {})
    return _full(conn, number)


def cancel_incident(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> Record:
    """Cancel an open/investigating incident (duplicate, not an incident).

    Open actions are cancelled with the same reason so nothing is
    left dangling on a dead record.
    """
    require_incidents_schema(conn)
    clean_reason = require_text(reason, field="cancel reason", max_length=1000)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) not in ("open", "investigating"):
            raise StateError(f"incident {row['number']} is {row['status']}; it cannot be cancelled")
        moment = now_ts()
        guarded_incident_update(
            conn,
            row,
            "UPDATE incidents SET status = 'cancelled', cancel_reason = ?, "
            "updated_at = ? WHERE id = ? AND status IN ('open', 'investigating')",
            (clean_reason, moment, row["id"]),
        )
        conn.execute(
            "UPDATE incident_actions SET status = 'cancelled', cancel_reason = ?, "
            "updated_at = ? WHERE incident_id = ? "
            "AND status IN ('open', 'in_progress')",
            (f"incident cancelled: {clean_reason}", moment, row["id"]),
        )
        status_timeline(conn, row, f"Incident cancelled: {clean_reason}", actor)
        _audit(conn, actor, "cancel", str(row["number"]), {"reason": clean_reason})
    return _full(conn, number)
