"""Service-ticket message handlers for snapshot import.

Messages are consumed one-for-one as append-only history under
their ticket: a new message cannot land under a pre-existing
closed ticket (the service requires an explicit reopen first),
and an existing message is never rewritten. After the import,
the first-response stamp of each created ticket is re-judged
against its thread, because that stamp is derived from the
first public agent message.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _child_upsert,
    _consumed_existing,
    _existing_row,
    _history_guard,
    _parent_row,
    _required_timestamp,
    _text,
    _timestamp,
)
from frostline.servicedesk_common import AUTHOR_ROLES
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_MESSAGE_KINDS = ("public", "internal", "system")
_ALL_ROLES = (*AUTHOR_ROLES, "system")


def import_service_ticket_messages(imp: _Importer, rows: list[Any]) -> None:
    fields = ("kind", "author_role", "author", "body", "entry_at", "created_at")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "ticket_number"), field="ticket number")
        ticket = _parent_row(imp.conn, "service_tickets", "number", number, "service ticket")
        kind = require_choice(_text(row, "kind", default="public"), _MESSAGE_KINDS, field="kind")
        role = require_choice(
            _text(row, "author_role", default="agent"), _ALL_ROLES, field="author role"
        )
        if (kind == "system") != (role == "system"):
            raise ValidationError("a system message needs a system author, and vice versa")
        if kind == "internal" and role != "agent":
            raise ValidationError("an internal note is agent-only")
        entry_at = _required_timestamp(row, "entry_at")
        if entry_at < str(ticket["opened_at"]):
            raise ValidationError(f"message at {entry_at} predates ticket {number} opening")
        values = (
            kind,
            role,
            optional_text(_text(row, "author"), field="author"),
            require_text(_text(row, "body"), field="message body", max_length=4000),
            entry_at,
            _timestamp(row, "created_at"),
        )
        candidates = imp.conn.execute(
            "SELECT * FROM service_ticket_messages WHERE ticket_id = ? "
            "AND kind = ? AND author_role = ? AND author = ? AND body = ? "
            "AND entry_at = ? AND created_at = ? ORDER BY id",
            (int(ticket["id"]), *values),
        ).fetchall()
        key = (int(ticket["id"]), *values)
        existing_row = _consumed_existing(consumed, key, list(candidates))
        _child_upsert(
            imp,
            "service_ticket_messages",
            f"{number}@{entry_at}/{kind}",
            existing_row,
            parent=(
                "service_tickets",
                number,
                str(ticket["status"]),
                ("closed",),
                f"ticket {number} is closed",
            ),
            table="service_ticket_messages",
            fields=fields,
            values=values,
            insert_prefix=("ticket_id",),
            insert_values=(int(ticket["id"]), *values),
            before_update=_history_guard(
                existing_row,
                label=f"message on {number}",
                fields=fields,
                values=values,
            ),
        )

    imp._each("service_ticket_messages", rows, handle)


def validate_servicedesk_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge first response for tickets this import created.

    The stamp is derived from the thread: the first public agent
    message, or empty when no agent has answered publicly yet.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("service_tickets", number):
            continue
        ticket = _existing_row(imp.conn, "service_tickets", "number", number)
        if ticket is None:
            continue
        first = imp.conn.execute(
            "SELECT MIN(entry_at) AS first_at FROM service_ticket_messages "
            "WHERE ticket_id = ? AND kind = 'public' AND author_role = 'agent'",
            (int(ticket["id"]),),
        ).fetchone()
        expected = "" if first is None or first["first_at"] is None else str(first["first_at"])
        if str(ticket["first_response_at"]) != expected:
            imp.errors.append(
                {
                    "entity": "service_tickets",
                    "key": number,
                    "error": f"ticket {number} first response "
                    f"{ticket['first_response_at'] or 'none'} is not the first "
                    f"public agent message {expected or 'none'}",
                }
            )
