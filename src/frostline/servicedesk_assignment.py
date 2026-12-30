"""Service desk assignment, priority, and conversation messages.

Split from :mod:`frostline.servicedesk` (which owns ticket creation
and lookup) so each module stays reviewable. Priority changes
recompute both SLA deadlines from the opening time, and the first
public agent message stamps the first response; internal notes
never do. A customer reply on a resolved ticket reopens it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.servicedesk import get_ticket
from frostline.servicedesk_common import (
    ACTIVE_STATUSES,
    AUTHOR_ROLES,
    MESSAGE_KINDS,
    PRIORITIES,
    _audit,
    _clean_ts,
    _deadlines,
    _last_conversation_at,
    _system_message,
    _ticket_row,
)
from frostline.servicedesk_schema import require_servicedesk_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text, require_choice, require_text


def assign_ticket(
    conn: sqlite3.Connection, number: str, *, assignee: str, actor: str | None = None
) -> Record:
    """Assign (or reassign) an active ticket; empty unassigns."""
    require_servicedesk_schema(conn)
    clean_assignee = optional_text(assignee, field="assignee")
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        if str(row["status"]) not in ACTIVE_STATUSES:
            raise StateError(f"ticket {row['number']} is {row['status']}; it cannot be assigned")
        conn.execute(
            "UPDATE service_tickets SET assignee = ?, updated_at = ? WHERE id = ?",
            (clean_assignee, now_ts(), row["id"]),
        )
        body = f"Assigned to {clean_assignee}." if clean_assignee else "Unassigned."
        _system_message(conn, int(row["id"]), body)
        _audit(
            conn,
            actor=actor,
            action="servicedesk.ticket.assign",
            number=str(row["number"]),
            detail={"assignee": clean_assignee},
        )
    return get_ticket(conn, number)


def set_priority(
    conn: sqlite3.Connection, number: str, *, priority: str, actor: str | None = None
) -> Record:
    """Change priority, recomputing both deadlines from opening."""
    require_servicedesk_schema(conn)
    clean_priority = require_choice(priority, PRIORITIES, field="priority")
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        if str(row["status"]) not in ACTIVE_STATUSES:
            raise StateError(f"ticket {row['number']} is {row['status']}; its priority is settled")
        response_due, resolution_due = _deadlines(conn, clean_priority, str(row["opened_at"]))
        conn.execute(
            "UPDATE service_tickets SET priority = ?, response_due_at = ?, "
            "resolution_due_at = ?, updated_at = ? WHERE id = ?",
            (clean_priority, response_due, resolution_due, now_ts(), row["id"]),
        )
        _system_message(
            conn,
            int(row["id"]),
            f"Priority changed from {row['priority']} to {clean_priority}; "
            f"response due {response_due}, resolution due {resolution_due}.",
        )
        _audit(
            conn,
            actor=actor,
            action="servicedesk.ticket.priority",
            number=str(row["number"]),
            detail={"from": str(row["priority"]), "to": clean_priority},
        )
    return get_ticket(conn, number)


def add_message(
    conn: sqlite3.Connection,
    number: str,
    *,
    body: str,
    kind: str = "public",
    author: str = "",
    author_role: str = "agent",
    entry_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Append a message to the thread.

    The first public agent message stamps the first response. A
    customer message on a resolved ticket reopens it (the customer
    is saying the fix did not hold); a closed ticket refuses new
    messages until it is reopened explicitly. Internal notes are
    agent-only by construction.
    """
    require_servicedesk_schema(conn)
    clean_body = require_text(body, field="message", max_length=4000)
    clean_kind = require_choice(kind, MESSAGE_KINDS, field="message kind")
    clean_role = require_choice(author_role, AUTHOR_ROLES, field="author role")
    clean_author = optional_text(author, field="author")
    if clean_kind == "internal" and clean_role != "agent":
        raise ValidationError("internal notes can only be written by an agent")
    moment = _clean_ts(entry_at, field="entry at") if entry_at is not None else now_ts()
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        status = str(row["status"])
        if status == "closed":
            raise StateError(f"ticket {row['number']} is closed; reopen it before replying")
        if parse_ts(moment) < parse_ts(str(row["opened_at"])):
            raise ValidationError("message must not precede the ticket opening")
        last = _last_conversation_at(conn, int(row["id"]))
        if last is not None and parse_ts(moment) < parse_ts(last):
            raise ValidationError("message must not precede the previous thread entry")
        if status == "resolved" and parse_ts(moment) < parse_ts(str(row["resolved_at"])):
            raise ValidationError("message must not precede the resolution")
        conn.execute(
            "INSERT INTO service_ticket_messages (ticket_id, kind, author_role, author, "
            "body, entry_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["id"], clean_kind, clean_role, clean_author, clean_body, moment, now_ts()),
        )
        updates = ["updated_at = ?"]
        params: list[Any] = [now_ts()]
        if clean_kind == "public" and clean_role == "agent" and not row["first_response_at"]:
            updates.append("first_response_at = ?")
            params.append(moment)
        reopened = status == "resolved" and clean_role == "customer"
        if reopened:
            updates.append("status = ?")
            params.append("in_progress" if row["assignee"] else "open")
            updates.append("resolved_at = ''")
            updates.append("resolution_note = ''")
            updates.append("reopened_count = reopened_count + 1")
        conn.execute(
            f"UPDATE service_tickets SET {', '.join(updates)} WHERE id = ?",  # noqa: S608
            (*params, row["id"]),
        )
        if reopened:
            _system_message(conn, int(row["id"]), "Reopened by customer reply.", entry_at=moment)
        _audit(
            conn,
            actor=actor,
            action="servicedesk.ticket.message",
            number=str(row["number"]),
            detail={"kind": clean_kind, "author_role": clean_role, "reopened": reopened},
        )
    return get_ticket(conn, number)
