"""Visitor gate close-out: check-out, cancel, and no-show.

Split from :mod:`frostline.visitors_gate` (which owns check-in and
walk-in) so each module stays reviewable.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text
from frostline.visitors_common import _clean_ts, _visit_row, audit_visit
from frostline.visitors_schema import require_visitors_schema


def check_out(
    conn: sqlite3.Connection,
    number: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Check a visitor out; the badge is free for the next visitor."""
    require_visitors_schema(conn)
    checked_at = (
        _clean_ts(at, field="checked out at", not_future=True) if at is not None else now_ts()
    )
    with db_module.transaction(conn):
        visit = _visit_row(conn, number)
        if str(visit["status"]) != "checked_in":
            raise StateError(
                f"visit {visit['number']} is {visit['status']}; "
                "only a checked-in visit can check out"
            )
        if parse_ts(checked_at) < parse_ts(str(visit["checked_in_at"])):
            raise ValidationError(
                f"check-out {checked_at} is before check-in {visit['checked_in_at']}"
            )
        cursor = conn.execute(
            "UPDATE visits SET status = 'checked_out', checked_out_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'checked_in'",
            (checked_at, now_ts(), visit["id"]),
        )
        if cursor.rowcount != 1:  # pragma: no cover - serialized by BEGIN IMMEDIATE
            raise StateError(f"visit {visit['number']} changed under check-out; retry")
        audit_visit(
            conn,
            actor,
            "check_out",
            visit["number"],
            {"badge_number": visit["badge_number"], "checked_out_at": checked_at},
        )
        return row_to_dict(_visit_row(conn, str(visit["number"])))


def _close_expected(
    conn: sqlite3.Connection,
    number: str,
    *,
    target: str,
    reason: str,
    actor: str | None,
) -> Record:
    require_visitors_schema(conn)
    clean_reason = optional_text(reason, field="reason")
    with db_module.transaction(conn):
        visit = _visit_row(conn, number)
        if str(visit["status"]) == target:
            return row_to_dict(visit)
        if str(visit["status"]) != "expected":
            raise StateError(
                f"visit {visit['number']} is {visit['status']}; "
                f"only an expected visit can become {target}"
            )
        conn.execute(
            "UPDATE visits SET status = ?, cancel_reason = ?, updated_at = ? WHERE id = ?",
            (target, clean_reason, now_ts(), visit["id"]),
        )
        audit_visit(conn, actor, target, visit["number"], {"reason": clean_reason})
        return row_to_dict(_visit_row(conn, str(visit["number"])))


def cancel_visit(
    conn: sqlite3.Connection, number: str, *, reason: str = "", actor: str | None = None
) -> Record:
    """Cancel an expected visit before the visitor arrives."""
    return _close_expected(conn, number, target="cancelled", reason=reason, actor=actor)


def mark_no_show(
    conn: sqlite3.Connection, number: str, *, reason: str = "", actor: str | None = None
) -> Record:
    """Mark an expected visit whose visitor never arrived."""
    return _close_expected(conn, number, target="no_show", reason=reason, actor=actor)
