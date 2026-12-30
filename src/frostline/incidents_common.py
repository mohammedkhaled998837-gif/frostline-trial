"""Shared constants and row helpers for the incident modules.

Incidents are split across :mod:`frostline.incidents` (reporting and
investigation), :mod:`frostline.incidents_capa` (actions, the
effectiveness gate, closure), and :mod:`frostline.incidents_reports`.
This module holds what they all need so no module imports a sibling
just to share a constant or the incident lookup.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict

from frostline import audit
from frostline.chambers_common import Record
from frostline.errors import NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import clean_ts as clean_ts  # noqa: PLC0414 - re-exported
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_code

CATEGORIES = ("temperature", "equipment", "safety", "quality", "security")
SEVERITIES = ("low", "medium", "high", "critical")
STATUSES = ("open", "investigating", "awaiting_verification", "closed", "cancelled")
ACTION_KINDS = ("corrective", "preventive")
ACTION_STATUSES = ("open", "in_progress", "completed", "cancelled")
TIMELINE_KINDS = (
    "note",
    "status",
    "containment",
    "root_cause",
    "action",
    "effectiveness",
    "link",
)
EFFECTIVENESS_RESULTS = ("pass", "fail")
TERMINAL_STATUSES = ("closed", "cancelled")


class CompletionKwargs(TypedDict, total=False):
    """Note, moment, and actor for completing an incident or risk action."""

    completion_note: str
    completed_at: str | None
    actor: str | None


INCIDENT_SELECT = (
    "SELECT i.*, s.code AS site_code, c.code AS chamber_code, "
    "(SELECT COUNT(*) FROM incident_actions a WHERE a.incident_id = i.id "
    "AND a.status IN ('open', 'in_progress')) AS open_action_count, "
    "(SELECT COUNT(*) FROM incident_actions a WHERE a.incident_id = i.id "
    "AND a.status = 'completed') AS completed_action_count "
    "FROM incidents i "
    "LEFT JOIN sites s ON s.id = i.site_id "
    "LEFT JOIN chambers c ON c.id = i.chamber_id "
)


def incident_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="incident number")
    row: sqlite3.Row | None = conn.execute(
        INCIDENT_SELECT + "WHERE i.number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("incident", normalized)
    return row


def incident_dict(row: sqlite3.Row) -> Record:
    return row_to_dict(row)


def add_timeline(
    conn: sqlite3.Connection,
    incident_id: int,
    *,
    kind: str,
    body: str,
    author: str | None,
    entry_at: str | None = None,
) -> None:
    moment = entry_at or now_ts()
    conn.execute(
        "INSERT INTO incident_timeline (incident_id, kind, body, author, entry_at, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (incident_id, kind, body, optional_text(author, field="author"), moment, now_ts()),
    )


def guarded_incident_update(
    conn: sqlite3.Connection, row: sqlite3.Row, sql: str, params: tuple[object, ...]
) -> None:
    """Run a status-guarded incident UPDATE, refusing a lost race."""
    cursor = conn.execute(sql, params)
    if cursor.rowcount != 1:
        raise StateError(f"incident {row['number']} changed underfoot; retry")


def guarded_status_update(  # noqa: PLR0917 - one argument per transition fact
    conn: sqlite3.Connection,
    label: str,
    table: str,
    assignments: str,
    params: tuple[object, ...],
    row_id: object,
    allowed: tuple[str, ...],
) -> None:
    """UPDATE one row while its status is allowed, stamping ``updated_at``."""
    cursor = conn.execute(
        f"UPDATE {table} SET {assignments}, updated_at = ? WHERE id = ? "  # noqa: S608
        f"AND status IN ({', '.join('?' for _ in allowed)})",
        (*params, now_ts(), row_id, *allowed),
    )
    if cursor.rowcount != 1:
        raise StateError(f"{label} changed underfoot; retry")


def status_timeline(
    conn: sqlite3.Connection, row: sqlite3.Row, body: str, actor: str | None
) -> None:
    """Append the status timeline entry a transition leaves behind."""
    add_timeline(conn, int(row["id"]), kind="status", body=body, author=actor)


_audit = audit.entity_recorder("incident", "incident")


def require_not_terminal(row: sqlite3.Row, *, verb: str) -> None:
    if str(row["status"]) in TERMINAL_STATUSES:
        raise StateError(f"incident {row['number']} is {row['status']}; it cannot {verb}")
