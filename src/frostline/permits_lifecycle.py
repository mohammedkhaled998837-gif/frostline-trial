"""Permit lifecycle after acceptance: suspend, extend, hand back.

Split from :mod:`frostline.permits` at the lifecycle seam and
re-exported there. Suspension keeps the chamber held, extension
re-judges the overlap conflict, and closure is the handback --
note, name, and every isolation restored. The terminal transitions
(close and cancel) live in :mod:`frostline.permits_lifecycle_terminal`
(split for size) and are re-exported below.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.permits_common import (
    LIVE_STATUSES,
    _audit,
    _check_chamber_conflict,
    _clean_ts,
    _event,
    _moment,
    _permit_dict,
    _permit_row,
    _require_status,
    _transition,
    _validity_window,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import require_text


def suspend_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Suspend an active permit; the chamber stays held."""
    require_permits_schema(conn)
    clean_reason = require_text(reason, field="suspension reason", max_length=500)
    suspended_at = _moment(at, field="suspended at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("active",), "suspending")
        if parse_ts(suspended_at) < parse_ts(str(permit["accepted_at"])):
            raise ValidationError(
                f"suspended at {suspended_at} is before accepted at {permit['accepted_at']}"
            )
        _transition(
            conn,
            permit,
            to_status="suspended",
            assignments="suspended_at = ?, suspension_reason = ?",
            params=(suspended_at, clean_reason),
        )
        _event(
            conn,
            int(permit["id"]),
            kind="suspended",
            at=suspended_at,
            note=clean_reason,
        )
        _audit(conn, actor, "permit.suspend", permit["number"], {"reason": clean_reason})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def resume_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Resume a suspended permit inside its validity window."""
    require_permits_schema(conn)
    resumed_at = _moment(at, field="resumed at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("suspended",), "resuming")
        if parse_ts(resumed_at) < parse_ts(str(permit["suspended_at"])):
            raise ValidationError(
                f"resumed at {resumed_at} is before suspended at {permit['suspended_at']}"
            )
        if parse_ts(resumed_at) >= parse_ts(str(permit["valid_until"])):
            raise StateError(
                f"permit {permit['number']} expired {permit['valid_until']} while suspended; "
                "close it with a handback instead of resuming"
            )
        unapplied = conn.execute(
            "SELECT point FROM permit_isolations WHERE permit_id = ? "
            "AND restored_at <> '' ORDER BY id",
            (permit["id"],),
        ).fetchall()
        if unapplied:
            names = ", ".join(repr(str(row["point"])) for row in unapplied)
            raise StateError(
                f"permit {permit['number']} isolation point(s) were restored while "
                f"suspended: {names}; re-apply them before resuming"
            )
        _transition(
            conn,
            permit,
            to_status="active",
            assignments="suspended_at = '', suspension_reason = ''",
            params=(),
        )
        _event(conn, int(permit["id"]), kind="resumed", at=resumed_at)
        _audit(conn, actor, "permit.resume", permit["number"], {"resumed_at": resumed_at})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def extend_validity(
    conn: sqlite3.Connection,
    number: str,
    *,
    valid_until: str,
    reason: str,
    actor: str | None = None,
) -> Record:
    """Extend a live permit's window; the chamber conflict re-judges."""
    require_permits_schema(conn)
    clean_reason = require_text(reason, field="extension reason", max_length=500)
    new_until = _clean_ts(valid_until, field="valid until")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, LIVE_STATUSES, "extending")
        if parse_ts(new_until) <= parse_ts(str(permit["valid_until"])):
            raise ValidationError(
                f"new valid until {new_until} must be after current {permit['valid_until']}"
            )
        _validity_window(str(permit["valid_from"]), new_until)
        _check_chamber_conflict(
            conn,
            chamber_id=int(permit["chamber_id"]) if permit["chamber_id"] is not None else None,
            valid_from=str(permit["valid_from"]),
            valid_until=new_until,
            exclude_permit_id=int(permit["id"]),
        )
        cursor = conn.execute(
            "UPDATE permits SET valid_until = ?, updated_at = ? WHERE id = ? AND status = ?",
            (new_until, now_ts(), permit["id"], permit["status"]),
        )
        if cursor.rowcount != 1:
            raise StateError(f"permit {permit['number']} changed under you; reload and retry")
        _event(
            conn,
            int(permit["id"]),
            kind="extended",
            at=now_ts(),
            note=f"until {new_until}: {clean_reason}",
        )
        _audit(
            conn,
            actor,
            "permit.extend",
            permit["number"],
            {"valid_until": new_until, "reason": clean_reason},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


# Terminal transitions live in permits_lifecycle_terminal (split for
# size); re-exported here so callers see one lifecycle module.
from frostline.permits_lifecycle_terminal import cancel_permit as cancel_permit  # noqa: E402, PLC0414
from frostline.permits_lifecycle_terminal import close_permit as close_permit  # noqa: E402, PLC0414
