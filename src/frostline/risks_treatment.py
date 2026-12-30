"""Risk treatment: treatment actions and the workflow.

Treatment actions are the commitments meant to bring the residual
score down further; controls (what the score already credits) live
in :mod:`frostline.risks_controls`. The
status workflow (treating, monitoring, accepted, closed, reopened)
lives here too because every transition is gated on the state of
the treatment actions: no treating without an open action, no
monitoring or acceptance or closure while one is still open.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.incidents_common import guarded_status_update
from frostline.risks_common import _audit, require_status, risk_dict, risk_row
from frostline.risks_controls import list_controls
from frostline.risks_schema import require_risks_schema
from frostline.timeutil import now_ts, today_utc
from frostline.validation import optional_text, require_text


def _plus_interval(row: sqlite3.Row) -> str:
    try:
        return (today_utc() + timedelta(days=int(row["review_interval_days"]))).isoformat()
    except OverflowError:
        raise ValidationError("next review date runs past the end of the calendar") from None


def _transition(
    conn: sqlite3.Connection,
    number: str,
    *,
    verb: str,
    allowed: tuple[str, ...],
    assignments: str,
    params: tuple[object, ...],
    audit_action: str,
    detail: dict[str, Any],
    actor: str | None,
    guard: str = "",
) -> sqlite3.Row:
    """Guarded status transition; returns the pre-transition row."""
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_status(row, allowed, verb=verb)
        if guard == "open_action" and int(row["open_action_count"]) == 0:
            raise StateError(
                f"risk {row['number']} has no open treatment action; add one before treating"
            )
        if guard in ("settled_actions", "no_open_actions") and int(row["open_action_count"]) > 0:
            raise StateError(
                f"risk {row['number']} still has open treatment actions; settle them first"
            )
        if guard == "settled_actions" and int(row["completed_action_count"]) == 0:
            raise StateError(f"risk {row['number']} has no completed treatment action to monitor")
        guarded_status_update(
            conn,
            f"risk {row['number']}",
            "risks",
            assignments,
            params,
            row["id"],
            allowed,
        )
        _audit(conn, actor, audit_action, row["number"], detail)
    return row


def _full(conn: sqlite3.Connection, number: str) -> Record:
    row = risk_row(conn, number)
    record = risk_dict(row)
    record["controls"] = list_controls(conn, str(row["number"]))
    record["actions"] = list_actions(conn, str(row["number"]))
    return record


def start_treatment(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Assessed -> treating; needs at least one open treatment action."""
    _transition(
        conn,
        number,
        verb="start treatment",
        allowed=("assessed",),
        assignments="status = 'treating'",
        params=(),
        audit_action="treat",
        detail={},
        actor=actor,
        guard="open_action",
    )
    return _full(conn, number)


def start_monitoring(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Treating -> monitoring once treatment actions have settled."""
    _transition(
        conn,
        number,
        verb="start monitoring",
        allowed=("treating",),
        assignments="status = 'monitoring'",
        params=(),
        audit_action="monitor",
        detail={},
        actor=actor,
        guard="settled_actions",
    )
    return _full(conn, number)


def accept_risk(
    conn: sqlite3.Connection,
    number: str,
    *,
    accepted_by: str,
    note: str,
    actor: str | None = None,
) -> Record:
    """Accept the residual score deliberately, with a named owner.

    Acceptance is a decision, not an omission: it needs who accepted
    and why, no treatment action may still be open, and the risk
    stays on the review cycle.
    """
    clean_by = require_text(accepted_by, field="accepted by")
    clean_note = require_text(note, field="acceptance note", max_length=2000)
    _transition(
        conn,
        number,
        verb="be accepted",
        allowed=("assessed", "treating", "monitoring"),
        assignments="status = 'accepted', accepted_by = ?, accepted_at = ?, acceptance_note = ?",
        params=(clean_by, now_ts(), clean_note),
        audit_action="accept",
        detail={"accepted_by": clean_by},
        actor=actor,
        guard="no_open_actions",
    )
    return _full(conn, number)


def close_risk(
    conn: sqlite3.Connection, number: str, *, note: str = "", actor: str | None = None
) -> Record:
    """Close a monitored or accepted risk with no open actions."""
    clean_note = optional_text(note, field="closure note", max_length=2000)
    _transition(
        conn,
        number,
        verb="close",
        allowed=("monitoring", "accepted"),
        assignments="status = 'closed', closed_at = ?, closure_note = ?",
        params=(now_ts(), clean_note),
        audit_action="close",
        detail={},
        actor=actor,
        guard="no_open_actions",
    )
    return _full(conn, number)


def reopen_risk(
    conn: sqlite3.Connection, number: str, *, reason: str, actor: str | None = None
) -> Record:
    """Bring a closed or accepted risk back under treatment.

    The next review is rescheduled one interval from today, so a
    reopened risk is judged again on the normal cycle rather than
    instantly overdue for a review nobody could have done.
    """
    clean_reason = require_text(reason, field="reopen reason", max_length=1000)
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_status(row, ("closed", "accepted"), verb="reopen")
        guarded_status_update(
            conn,
            f"risk {row['number']}",
            "risks",
            "status = 'treating', closed_at = '', closure_note = '', "
            "accepted_by = '', accepted_at = '', acceptance_note = '', "
            "next_review_date = ?",
            (_plus_interval(row),),
            row["id"],
            ("closed", "accepted"),
        )
        _audit(conn, actor, "reopen", row["number"], {"reason": clean_reason})
    return _full(conn, number)


# Treatment actions, re-exported so callers keep one import;
# defined in risks_actions.
from frostline.risks_actions import _action_row as _action_row  # noqa: E402, PLC0414
from frostline.risks_actions import _settle_action as _settle_action  # noqa: E402, PLC0414
from frostline.risks_actions import add_action as add_action  # noqa: E402, PLC0414
from frostline.risks_actions import cancel_action as cancel_action  # noqa: E402, PLC0414
from frostline.risks_actions import complete_action as complete_action  # noqa: E402, PLC0414
from frostline.risks_actions import get_action as get_action  # noqa: E402, PLC0414
from frostline.risks_actions import list_actions as list_actions  # noqa: E402, PLC0414
from frostline.risks_actions import start_action as start_action  # noqa: E402, PLC0414
