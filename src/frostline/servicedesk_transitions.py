"""Service desk ticket transitions and CSAT (split from servicedesk)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.incidents_common import guarded_status_update
from frostline.servicedesk import get_ticket
from frostline.servicedesk_common import (
    _TRANSITIONS,
    _clean_ts,
    _last_conversation_at,
    _system_message,
    _ticket_row,
)
from frostline.servicedesk_common import ticket_audit as _audit
from frostline.servicedesk_schema import require_servicedesk_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text, require_int_range


def _transition(
    conn: sqlite3.Connection,
    number: str,
    target: str,
    *,
    actor: str | None,
    note: str = "",
    at: str | None = None,
) -> Record:
    require_servicedesk_schema(conn)
    allowed, verb = _TRANSITIONS[target]
    moment = _clean_ts(at, field="transition at") if at is not None else now_ts()
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        status = str(row["status"])
        if status not in allowed:
            raise StateError(f"ticket {row['number']} is {status}; it cannot {verb} it")
        if parse_ts(moment) < parse_ts(str(row["opened_at"])):
            raise ValidationError("transition must not precede the ticket opening")
        if target == "resolved":
            last = _last_conversation_at(conn, int(row["id"]))
            if last is not None and parse_ts(moment) < parse_ts(last):
                raise ValidationError("resolution must not precede the previous thread entry")
        assignments = ["status = ?"]
        params: list[Any] = [target]
        if target == "resolved":
            assignments += ["resolved_at = ?", "resolution_note = ?"]
            params += [moment, note]
        if target == "closed":
            assignments.append("closed_at = ?")
            params.append(moment)
        guarded_status_update(
            conn,
            f"ticket {row['number']}",
            "service_tickets",
            ", ".join(assignments),
            tuple(params),
            row["id"],
            (status,),
        )
        body = f"Status changed from {status} to {target}."
        if note:
            body += f" {note}"
        _system_message(conn, int(row["id"]), body, entry_at=moment)
        _audit(conn, actor, f"ticket.{target}", row["number"], {"from": status})
    return get_ticket(conn, number)


def start_ticket(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Move an open or waiting ticket into progress."""
    return _transition(conn, number, "in_progress", actor=actor)


def wait_ticket(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Park a ticket while waiting on the customer."""
    return _transition(conn, number, "waiting", actor=actor)


def resolve_ticket(
    conn: sqlite3.Connection,
    number: str,
    *,
    resolution_note: str = "",
    resolved_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Resolve an active ticket, stamping the resolution time."""
    note = optional_text(resolution_note, field="resolution note", max_length=2000)
    return _transition(conn, number, "resolved", actor=actor, note=note, at=resolved_at)


def close_ticket(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Close a resolved ticket."""
    return _transition(conn, number, "closed", actor=actor)


def reopen_ticket(
    conn: sqlite3.Connection, number: str, *, reason: str = "", actor: str | None = None
) -> Record:
    """Reopen a resolved or closed ticket, clearing its stamps."""
    require_servicedesk_schema(conn)
    clean_reason = optional_text(reason, field="reopen reason", max_length=2000)
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        status = str(row["status"])
        if status not in ("resolved", "closed"):
            raise StateError(f"ticket {row['number']} is {status}; it cannot be reopened")
        target = "in_progress" if row["assignee"] else "open"
        guarded_status_update(
            conn,
            f"ticket {row['number']}",
            "service_tickets",
            "status = ?, resolved_at = '', resolution_note = '', closed_at = '', "
            "reopened_count = reopened_count + 1",
            (target,),
            row["id"],
            (status,),
        )
        body = f"Reopened from {status}."
        if clean_reason:
            body += f" {clean_reason}"
        _system_message(conn, int(row["id"]), body)
        detail = {"from": status, "reason": clean_reason}
        _audit(conn, actor, "ticket.reopen", row["number"], detail)
    return get_ticket(conn, number)


def record_csat(
    conn: sqlite3.Connection,
    number: str,
    *,
    score: int,
    comment: str = "",
    actor: str | None = None,
) -> Record:
    """Record the customer's satisfaction score, once, after resolution."""
    require_servicedesk_schema(conn)
    clean_score = require_int_range(score, field="CSAT score", minimum=1, maximum=5)
    clean_comment = optional_text(comment, field="CSAT comment", max_length=2000)
    with db_module.transaction(conn):
        row = _ticket_row(conn, number)
        if str(row["status"]) not in ("resolved", "closed"):
            raise StateError(
                f"ticket {row['number']} is {row['status']}; CSAT needs a resolved ticket"
            )
        if row["csat_score"] is not None:
            raise ConflictError(f"ticket {row['number']} already has a CSAT score")
        conn.execute(
            "UPDATE service_tickets SET csat_score = ?, csat_comment = ?, "
            "csat_at = ?, updated_at = ? WHERE id = ? AND csat_score IS NULL",
            (clean_score, clean_comment, now_ts(), now_ts(), row["id"]),
        )
        _system_message(conn, int(row["id"]), f"CSAT recorded: {clean_score}/5.")
        _audit(conn, actor, "ticket.csat", row["number"], {"score": clean_score})
    return get_ticket(conn, number)
