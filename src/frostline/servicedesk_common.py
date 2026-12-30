"""Shared constants, SLA policy, and row helpers for the service desk.

Tickets are split across :mod:`frostline.servicedesk` (lifecycle
and conversation) and :mod:`frostline.servicedesk_reports` (SLA
breaches and statistics). This module holds what they share: the
vocabularies, the ticket lookup, the audit/system-message writers,
and the SLA policy accessors that turn a priority into deadlines.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.servicedesk_schema import require_servicedesk_schema
from frostline.timeutil import clean_ts, format_ts, now_ts, parse_ts
from frostline.validation import require_choice, require_code, require_int_range

CATEGORIES = ("billing", "delivery", "stock", "quality", "temperature", "access", "other")
PRIORITIES = ("low", "normal", "high", "urgent")
STATUSES = ("open", "in_progress", "waiting", "resolved", "closed")
CHANNELS = ("email", "phone", "portal", "internal")
MESSAGE_KINDS = ("public", "internal")
AUTHOR_ROLES = ("agent", "customer")
ACTIVE_STATUSES = ("open", "in_progress", "waiting")
MAX_SLA_MINUTES = 525_600  # one year; a longer promise is a typo

TICKET_SELECT = (
    "SELECT t.*, c.code AS customer_code, c.name AS customer_name, "
    "(SELECT COUNT(*) FROM service_ticket_messages m WHERE m.ticket_id = t.id) "
    "AS message_count "
    "FROM service_tickets t JOIN customers c ON c.id = t.customer_id "
)

# Allowed transitions and the verb each one answers to. Reopen is
# its own function because it also clears the resolution stamps.
_TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "in_progress": (("open", "waiting"), "start work on"),
    "waiting": (("open", "in_progress"), "park"),
    "resolved": (ACTIVE_STATUSES, "resolve"),
    "closed": (("resolved",), "close"),
}


def _clean_ts(value: object, *, field: str) -> str:
    """The shared timestamp guard; desk stamps are never future."""
    return clean_ts(value, field=field, not_future=True)


def _ticket_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="ticket number")
    row: sqlite3.Row | None = conn.execute(
        TICKET_SELECT + "WHERE t.number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("ticket", normalized)
    return row


def _audit(
    conn: sqlite3.Connection, actor: str | None, action: str, number: str, detail: dict[str, Any]
) -> None:
    audit.record(conn, actor, action, "service_ticket", number, detail)


# Suffix-action recorder; _audit stays for full-action keyword callers.
ticket_audit = audit.entity_recorder("service_ticket", "servicedesk")


def _last_conversation_at(conn: sqlite3.Connection, ticket_id: int) -> str | None:
    """Latest operator/customer message time; system stamps use now."""
    row = conn.execute(
        "SELECT MAX(entry_at) AS last_at FROM service_ticket_messages "
        "WHERE ticket_id = ? AND kind <> 'system'",
        (ticket_id,),
    ).fetchone()
    return str(row["last_at"]) if row is not None and row["last_at"] else None


def _system_message(
    conn: sqlite3.Connection, ticket_id: int, body: str, *, entry_at: str | None = None
) -> None:
    moment = entry_at or now_ts()
    conn.execute(
        "INSERT INTO service_ticket_messages (ticket_id, kind, author_role, author, "
        "body, entry_at, created_at) VALUES (?, 'system', 'system', '', ?, ?, ?)",
        (ticket_id, body, moment, now_ts()),
    )


def _policy(conn: sqlite3.Connection, priority: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM service_sla_policies WHERE priority = ?", (priority,)
    ).fetchone()
    if row is None:  # pragma: no cover - seeded for every priority
        raise StateError(f"no SLA policy configured for priority {priority}")
    return row  # type: ignore[no-any-return]


def _deadlines(conn: sqlite3.Connection, priority: str, opened_at: str) -> tuple[str, str]:
    policy = _policy(conn, priority)
    opened = parse_ts(opened_at)
    return (
        format_ts(opened + timedelta(minutes=int(policy["response_minutes"]))),
        format_ts(opened + timedelta(minutes=int(policy["resolution_minutes"]))),
    )


def list_sla_policies(conn: sqlite3.Connection) -> list[Record]:
    """The SLA target for every priority, most urgent first."""
    require_servicedesk_schema(conn)
    order = {priority: index for index, priority in enumerate(reversed(PRIORITIES))}
    rows = [row_to_dict(row) for row in conn.execute("SELECT * FROM service_sla_policies")]
    return sorted(rows, key=lambda row: order[str(row["priority"])])


def set_sla_policy(
    conn: sqlite3.Connection,
    priority: str,
    *,
    response_minutes: int,
    resolution_minutes: int,
    actor: str | None = None,
) -> Record:
    """Change one priority's SLA targets for future tickets.

    Tickets already open keep the deadlines they were promised;
    only a priority change on the ticket itself recomputes them.
    """
    require_servicedesk_schema(conn)
    clean_priority = require_choice(priority, PRIORITIES, field="priority")
    response = require_int_range(
        response_minutes, field="response minutes", minimum=1, maximum=MAX_SLA_MINUTES
    )
    resolution = require_int_range(
        resolution_minutes, field="resolution minutes", minimum=1, maximum=MAX_SLA_MINUTES
    )
    if resolution < response:
        raise ValidationError("resolution target must not be shorter than the response target")
    with db_module.transaction(conn):
        conn.execute(
            "INSERT INTO service_sla_policies (priority, response_minutes, "
            "resolution_minutes, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(priority) DO UPDATE SET response_minutes = excluded.response_minutes, "
            "resolution_minutes = excluded.resolution_minutes, "
            "updated_at = excluded.updated_at",
            (clean_priority, response, resolution, now_ts()),
        )
        detail = {"response_minutes": response, "resolution_minutes": resolution}
        ticket_audit(conn, actor, "sla.set", clean_priority, detail)
    return row_to_dict(_policy(conn, clean_priority))
