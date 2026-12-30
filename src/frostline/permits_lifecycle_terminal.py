"""Permit handback and cancellation: the terminal transitions.

Split from :mod:`frostline.permits_lifecycle` at the terminal seam
and re-exported there. Closure is the handback -- note, name, and
every isolation restored -- and cancellation ends a draft or issued
permit before work starts.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.permits_common import (
    LIVE_STATUSES,
    _audit,
    _event,
    _moment,
    _permit_dict,
    _permit_row,
    _require_status,
    _transition,
    _unrestored_points,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import require_text


def close_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    handback_note: str,
    closed_by: str | None = None,
    restore_isolations: bool = False,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Close a permit with its handback.

    Every applied isolation must be restored first, or confirmed
    restored as part of this handback (``restore_isolations``),
    which stamps them with the closing name and moment.
    """
    require_permits_schema(conn)
    clean_note = require_text(handback_note, field="handback note", max_length=1000)
    if not isinstance(restore_isolations, bool):
        raise ValidationError(
            f"restore isolations must be true or false, got {restore_isolations!r}"
        )
    closed_at = _moment(at, field="closed at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, LIVE_STATUSES, "closing")
        clean_by = (
            require_text(closed_by, field="closed by", max_length=80)
            if closed_by is not None
            else str(permit["acceptor"])
        )
        if parse_ts(closed_at) < parse_ts(str(permit["issued_at"])):
            raise ValidationError(
                f"closed at {closed_at} is before issued at {permit['issued_at']}"
            )
        if str(permit["accepted_at"]) and parse_ts(closed_at) < parse_ts(
            str(permit["accepted_at"])
        ):
            raise ValidationError(
                f"closed at {closed_at} is before accepted at {permit['accepted_at']}"
            )
        if str(permit["suspended_at"]) and parse_ts(closed_at) < parse_ts(
            str(permit["suspended_at"])
        ):
            raise ValidationError(
                f"closed at {closed_at} is before suspended at {permit['suspended_at']}"
            )
        unrestored = _unrestored_points(conn, int(permit["id"]))
        if unrestored and not restore_isolations:
            names = ", ".join(repr(str(row["point"])) for row in unrestored)
            raise StateError(
                f"permit {permit['number']} isolation point(s) still applied: {names}; "
                "restore them, or confirm restoration in the handback"
            )
        if unrestored:
            latest_isolated = max(str(row["isolated_at"]) for row in unrestored)
            if parse_ts(closed_at) < parse_ts(latest_isolated):
                raise ValidationError(
                    f"closed at {closed_at} is before isolated at {latest_isolated}; "
                    "handback restoration cannot predate the isolation"
                )
            conn.execute(
                "UPDATE permit_isolations SET restored_at = ?, restored_by = ? "
                "WHERE permit_id = ? AND isolated_at <> '' AND restored_at = ''",
                (closed_at, clean_by, permit["id"]),
            )
        _transition(
            conn,
            permit,
            to_status="closed",
            assignments="closed_at = ?, closed_by = ?, handback_note = ?, "
            "suspended_at = '', suspension_reason = ''",
            params=(closed_at, clean_by, clean_note),
        )
        _event(
            conn,
            int(permit["id"]),
            kind="closed",
            at=closed_at,
            actor_name=clean_by,
            note=clean_note,
        )
        _audit(
            conn,
            actor,
            "permit.close",
            permit["number"],
            {"closed_by": clean_by, "isolations_restored": len(unrestored)},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def cancel_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> Record:
    """Cancel a draft or issued permit before work starts."""
    require_permits_schema(conn)
    clean_reason = require_text(reason, field="cancel reason", max_length=500)
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft", "issued"), "cancelling")
        unrestored = _unrestored_points(conn, int(permit["id"]))
        if unrestored:
            names = ", ".join(repr(str(row["point"])) for row in unrestored)
            raise StateError(
                f"permit {permit['number']} isolation point(s) still applied: {names}; "
                "restore them before cancelling"
            )
        _transition(
            conn,
            permit,
            to_status="cancelled",
            assignments="cancel_reason = ?",
            params=(clean_reason,),
        )
        _event(
            conn,
            int(permit["id"]),
            kind="cancelled",
            at=now_ts(),
            note=clean_reason,
        )
        _audit(conn, actor, "permit.cancel", permit["number"], {"reason": clean_reason})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)
