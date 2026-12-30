"""Customer service desk: tickets, conversation, and SLA promises.

A ticket moves ``open`` -> ``in_progress`` -> ``waiting`` (on the
customer) -> ``resolved`` -> ``closed``; resolved and closed
tickets can reopen, and a customer reply on a resolved ticket
reopens it automatically, because that is what the reply means.

SLA deadlines are snapshotted from the priority policy at creation
and recomputed from the opening time when the priority changes, so
the promise on the ticket always matches its current priority
without policy edits rewriting history. The first public agent
message stamps the first response; internal notes never do.

Every mutation appends a system message and an audit record inside
the same write transaction, and transitions use guarded updates so
two agents racing the same ticket cannot both win. Reports live in
:mod:`frostline.servicedesk_reports`.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.catalog import require_customer
from frostline.chambers_common import Record
from frostline.errors import StateError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.servicedesk_common import (
    CATEGORIES,
    CHANNELS,
    PRIORITIES,
    STATUSES,
    TICKET_SELECT,
    _audit,
    _clean_ts,
    _deadlines,
    _system_message,
    _ticket_row,
    list_sla_policies,
    set_sla_policy,
)
from frostline.servicedesk_schema import require_servicedesk_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_email,
    optional_text,
    pagination_params,
    require_choice,
    require_text,
    status_search_clauses,
    where_clause,
)

__all__ = [
    "add_message",
    "assign_ticket",
    "close_ticket",
    "create_ticket",
    "get_ticket",
    "list_sla_policies",
    "list_tickets",
    "record_csat",
    "reopen_ticket",
    "resolve_ticket",
    "set_priority",
    "set_sla_policy",
    "start_ticket",
    "wait_ticket",
]


def create_ticket(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    subject: str,
    category: str = "other",
    priority: str = "normal",
    description: str = "",
    channel: str = "email",
    requester_name: str = "",
    requester_email: str = "",
    assignee: str = "",
    opened_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Open a ticket for a customer, stamping its SLA deadlines.

    A closed customer cannot raise new tickets; a suspended one
    still can, because support is often how the suspension gets
    resolved. Naming an assignee starts the ticket in progress.
    """
    require_servicedesk_schema(conn)
    clean_category = require_choice(category, CATEGORIES, field="category")
    clean_priority = require_choice(priority, PRIORITIES, field="priority")
    clean_channel = require_choice(channel, CHANNELS, field="channel")
    clean_subject = require_text(subject, field="subject")
    clean_description = optional_text(description, field="description", max_length=4000)
    clean_requester = optional_text(requester_name, field="requester name")
    clean_email = optional_email(requester_email, field="requester email")
    clean_assignee = optional_text(assignee, field="assignee")
    opened = _clean_ts(opened_at, field="opened at") if opened_at is not None else now_ts()
    with db_module.transaction(conn):
        customer = require_customer(conn, customer_code)
        if str(customer["status"]) == "closed":
            raise StateError(f"customer {customer['code']} is closed; it cannot raise tickets")
        response_due, resolution_due = _deadlines(conn, clean_priority, opened)
        number = next_document_number(conn, prefix="TKT", table="service_tickets")
        status = "in_progress" if clean_assignee else "open"
        cursor = conn.execute(
            "INSERT INTO service_tickets (number, customer_id, category, priority, "
            "status, subject, description, channel, requester_name, requester_email, "
            "assignee, opened_at, response_due_at, resolution_due_at, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(customer["id"]),
                clean_category,
                clean_priority,
                status,
                clean_subject,
                clean_description,
                clean_channel,
                clean_requester,
                clean_email,
                clean_assignee,
                opened,
                response_due,
                resolution_due,
                now_ts(),
                now_ts(),
            ),
        )
        ticket_id = int(cursor.lastrowid or 0)
        _system_message(
            conn,
            ticket_id,
            f"Ticket opened ({clean_category}, {clean_priority}) via {clean_channel}: "
            f"{clean_subject}",
            entry_at=opened,
        )
        if clean_assignee:
            _system_message(conn, ticket_id, f"Assigned to {clean_assignee}.", entry_at=opened)
        _audit(
            conn,
            actor=actor,
            action="servicedesk.ticket.create",
            number=number,
            detail={"customer": str(customer["code"]), "priority": clean_priority},
        )
    return get_ticket(conn, number)


def get_ticket(conn: sqlite3.Connection, number: str) -> Record:
    """One ticket with its full message thread attached."""
    require_servicedesk_schema(conn)
    row = _ticket_row(conn, number)
    record = row_to_dict(row)
    record["messages"] = [
        row_to_dict(entry)
        for entry in conn.execute(
            "SELECT * FROM service_ticket_messages WHERE ticket_id = ? ORDER BY entry_at, id",
            (row["id"],),
        )
    ]
    return record


def list_tickets(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    customer_code: str | None = None,
    assignee: str | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    require_servicedesk_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=STATUSES,
        field="ticket status",
        search=search,
        search_columns=("t.number", "t.subject", "t.description"),
        status_column="t.status",
    )
    if category is not None:
        clauses.append("t.category = ?")
        params.append(require_choice(category, CATEGORIES, field="category"))
    if priority is not None:
        clauses.append("t.priority = ?")
        params.append(require_choice(priority, PRIORITIES, field="priority"))
    if customer_code is not None:
        clauses.append("t.customer_id = ?")
        params.append(int(require_customer(conn, customer_code)["id"]))
    if assignee is not None:
        clauses.append("t.assignee = ?")
        params.append(optional_text(assignee, field="assignee"))
    rows = conn.execute(
        f"{TICKET_SELECT}{where_clause(clauses)} "
        "ORDER BY t.opened_at DESC, t.id DESC LIMIT ? OFFSET ?",
        (*params, *pagination_params(limit, offset)),
    )
    return [row_to_dict(row) for row in rows]


# Assignment, priority, and messages live in
# ``servicedesk_assignment``; transitions and CSAT live in
# ``servicedesk_transitions`` (both split for size); re-exported
# here so callers see one service desk module.
from frostline.servicedesk_assignment import (  # noqa: E402
    add_message,
    assign_ticket,
    set_priority,
)
from frostline.servicedesk_transitions import (  # noqa: E402
    close_ticket,
    record_csat,
    reopen_ticket,
    resolve_ticket,
    start_ticket,
    wait_ticket,
)
