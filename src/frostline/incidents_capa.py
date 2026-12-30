"""The CAPA closure gate for incidents.

The gates are the point: an incident cannot await verification
until a root cause is recorded and every action is completed or
cancelled with at least one completed, and it cannot close until an
effectiveness check has passed. A failed check sends it back to
``investigating`` — the actions finished, but they did not work.
The action lifecycle itself lives in
:mod:`frostline.incidents_actions` and is re-exported here.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.incidents_common import (
    EFFECTIVENESS_RESULTS,
    _audit,
    add_timeline,
    clean_ts,
    guarded_incident_update,
    incident_row,
    status_timeline,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text, require_choice

__all__ = [
    "action_row",
    "add_action",
    "cancel_action",
    "cancel_incident",
    "close_incident",
    "complete_action",
    "get_action",
    "list_actions",
    "mark_awaiting_verification",
    "record_effectiveness",
    "start_action",
]


def mark_awaiting_verification(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> Record:
    """All actions settled and root cause known: ready to verify.

    Refuses while any action is open or in progress, when no action
    was ever completed (a CAPA with nothing done proves nothing),
    and until a root cause is recorded.
    """
    require_incidents_schema(conn)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) not in ("open", "investigating"):
            raise StateError(
                f"incident {row['number']} is {row['status']}; it cannot await verification"
            )
        if not str(row["root_cause"]):
            raise StateError(f"incident {row['number']} has no root cause recorded yet")
        if int(row["open_action_count"]) > 0:
            raise StateError(
                f"incident {row['number']} still has {row['open_action_count']} open action(s)"
            )
        if int(row["completed_action_count"]) == 0:
            raise StateError(
                f"incident {row['number']} has no completed action; there is nothing to verify"
            )
        guarded_incident_update(
            conn,
            row,
            "UPDATE incidents SET status = 'awaiting_verification', updated_at = ? "
            "WHERE id = ? AND status IN ('open', 'investigating')",
            (now_ts(), row["id"]),
        )
        status_timeline(
            conn, row, "All actions settled; awaiting effectiveness verification.", actor
        )
        _audit(conn, actor, "awaiting_verification", str(row["number"]), {})
    return _full(conn, number)


def record_effectiveness(
    conn: sqlite3.Connection,
    number: str,
    *,
    result: str,
    note: str = "",
    checked_by: str = "",
    checked_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record the effectiveness check on a settled incident.

    ``pass`` leaves the incident awaiting verification, ready to
    close. ``fail`` sends it back to ``investigating`` so new actions
    can be added; the failed check stays on the timeline.
    """
    require_incidents_schema(conn)
    clean_result = require_choice(result, EFFECTIVENESS_RESULTS, field="effectiveness result")
    clean_note = optional_text(note, field="effectiveness note", max_length=1000)
    clean_by = optional_text(checked_by, field="checked by")
    moment = (
        clean_ts(checked_at, field="checked at", not_future=True)
        if checked_at is not None
        else now_ts()
    )
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) != "awaiting_verification":
            raise StateError(
                f"incident {row['number']} is {row['status']}; effectiveness "
                "can only be checked while awaiting verification"
            )
        if parse_ts(moment) < parse_ts(str(row["occurred_at"])):
            raise ValidationError("effectiveness check must not precede the incident")
        latest = conn.execute(
            "SELECT MAX(completed_at) AS last FROM incident_actions "
            "WHERE incident_id = ? AND status = 'completed'",
            (row["id"],),
        ).fetchone()
        if latest is not None and latest["last"] and moment < str(latest["last"]):
            raise ValidationError("effectiveness check must not precede the actions it judges")
        previous = str(row["effectiveness_checked_at"])
        if previous and moment < previous:
            raise ValidationError("effectiveness check must not precede the previous check")
        to_status = "awaiting_verification" if clean_result == "pass" else "investigating"
        guarded_incident_update(
            conn,
            row,
            "UPDATE incidents SET status = ?, effectiveness_result = ?, "
            "effectiveness_note = ?, effectiveness_checked_by = ?, "
            "effectiveness_checked_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'awaiting_verification'",
            (to_status, clean_result, clean_note, clean_by, moment, now_ts(), row["id"]),
        )
        add_timeline(
            conn,
            int(row["id"]),
            kind="effectiveness",
            body=f"Effectiveness check {clean_result}"
            + (f" by {clean_by}" if clean_by else "")
            + (f": {clean_note}" if clean_note else ""),
            author=clean_by or actor,
            entry_at=moment,
        )
        _audit(conn, actor, "effectiveness", str(row["number"]), {"result": clean_result})
    return _full(conn, number)


# The CAPA action lifecycle lives in ``incidents_actions`` (split
# for size); re-exported here so callers see one CAPA module.
from frostline.incidents_actions import (  # noqa: E402
    action_row,
    add_action,
    cancel_action,
    complete_action,
    get_action,
    list_actions,
    start_action,
)

# Terminal transitions live in ``incidents_closure`` (split for
# size); re-exported here so callers see one CAPA module. ``_full``
# is read back by the gates above at call time.
from frostline.incidents_closure import (  # noqa: E402
    _full,
    cancel_incident,
    close_incident,
)
