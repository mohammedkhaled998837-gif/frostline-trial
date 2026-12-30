"""Service-desk handlers for snapshot import (format version 12).

SLA policies are keyed by priority, tickets by number, and
messages consumed one-for-one as append-only history. A closed
ticket is terminal: an identical re-import converges, any
rewrite is refused, and new messages cannot land under a
pre-existing closed ticket (the service requires an explicit
reopen first). Deadlines ride on the ticket as snapshotted at
creation, so policy edits never rewrite them; the first
response stamp is re-judged against the message thread.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _int,
    _opt_int,
    _opt_timestamp,
    _required_timestamp,
    _resolve_code,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.servicedesk_common import (
    ACTIVE_STATUSES,
    CATEGORIES,
    CHANNELS,
    MAX_SLA_MINUTES,
    PRIORITIES,
    STATUSES,
)
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _minutes(row: dict[str, Any], field: str) -> int:
    value = _int(row, field)
    if not 1 <= value <= MAX_SLA_MINUTES:
        raise ValidationError(f"{field} must be 1 to {MAX_SLA_MINUTES} minutes")
    return value


def import_service_sla_policies(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        priority = require_choice(_text(row, "priority"), PRIORITIES, field="priority")
        response = _minutes(row, "response_minutes")
        resolution = _minutes(row, "resolution_minutes")
        if resolution < response:
            raise ValidationError("resolution target must not be shorter than response target")
        values = (response, resolution, _timestamp(row, "updated_at"))
        existing_row = _existing_row(imp.conn, "service_sla_policies", "priority", priority)
        # Policies are seeded by the migration, so a restore
        # updates the seeded row rather than creating one; the
        # primary key is the priority itself, not an id.
        if existing_row is None:
            imp.conn.execute(
                "INSERT INTO service_sla_policies "
                "(priority, response_minutes, resolution_minutes, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (priority, *values),
            )
            imp.counts["service_sla_policies"]["created"] += 1
            imp.created_keys.add(("service_sla_policies", priority))
        elif imp.conflict("service_sla_policies", priority) == "update":
            imp.conn.execute(
                "UPDATE service_sla_policies SET response_minutes = ?, "
                "resolution_minutes = ?, updated_at = ? WHERE priority = ?",
                (*values, priority),
            )
            imp.counts["service_sla_policies"]["updated"] += 1

    imp._each("service_sla_policies", rows, handle)


def import_service_tickets(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "customer_id",
        "category",
        "priority",
        "status",
        "subject",
        "description",
        "channel",
        "requester_name",
        "requester_email",
        "assignee",
        "opened_at",
        "first_response_at",
        "response_due_at",
        "resolution_due_at",
        "resolved_at",
        "resolution_note",
        "closed_at",
        "reopened_count",
        "csat_score",
        "csat_comment",
        "csat_at",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="ticket number")
        status = require_choice(_text(row, "status", default="open"), STATUSES, field="status")
        opened_at = _required_timestamp(row, "opened_at")
        stamps = {
            "first_response_at": _opt_timestamp(row, "first_response_at"),
            "resolved_at": _opt_timestamp(row, "resolved_at"),
            "closed_at": _opt_timestamp(row, "closed_at"),
            "csat_at": _opt_timestamp(row, "csat_at"),
        }
        for field, stamp in stamps.items():
            if stamp and stamp < opened_at:
                raise ValidationError(f"ticket {number} {field} predates its opening")
        if status in ACTIVE_STATUSES and (stamps["resolved_at"] or stamps["closed_at"]):
            raise ValidationError(f"ticket {number} is {status} but carries finish stamps")
        if status == "resolved" and (not stamps["resolved_at"] or stamps["closed_at"]):
            raise ValidationError(f"ticket {number} is resolved but its stamps disagree")
        if status == "closed" and not stamps["closed_at"]:
            raise ValidationError(f"ticket {number} is closed but has no closed stamp")
        response_due = _required_timestamp(row, "response_due_at")
        resolution_due = _required_timestamp(row, "resolution_due_at")
        if response_due < opened_at or resolution_due < response_due:
            raise ValidationError(f"ticket {number} SLA deadlines disagree with its opening")
        csat = _opt_int(row, "csat_score")
        if csat is not None and not 1 <= csat <= 5:
            raise ValidationError("CSAT score must be 1 to 5")
        if (csat is None) != (not stamps["csat_at"]):
            raise ValidationError(f"ticket {number} CSAT score and stamp disagree")
        reopened = _int(row, "reopened_count")
        if reopened < 0:
            raise ValidationError("reopened count must not be negative")
        customer_code = require_code(_text(row, "customer_code"), field="customer code")
        values = (
            _resolve_code(imp.conn, "customers", "customer", customer_code),
            require_choice(_text(row, "category", default="other"), CATEGORIES, field="category"),
            require_choice(_text(row, "priority", default="normal"), PRIORITIES, field="priority"),
            status,
            require_text(_text(row, "subject"), field="subject"),
            optional_text(_text(row, "description"), field="description", max_length=2000),
            require_choice(_text(row, "channel", default="email"), CHANNELS, field="channel"),
            optional_text(_text(row, "requester_name"), field="requester name"),
            optional_email(_text(row, "requester_email"), field="requester email") or "",
            optional_text(_text(row, "assignee"), field="assignee"),
            opened_at,
            stamps["first_response_at"],
            response_due,
            resolution_due,
            stamps["resolved_at"],
            optional_text(_text(row, "resolution_note"), field="resolution note", max_length=1000),
            stamps["closed_at"],
            reopened,
            csat,
            optional_text(_text(row, "csat_comment"), field="CSAT comment", max_length=1000),
            stamps["csat_at"],
        )
        existing_row = _existing_row(imp.conn, "service_tickets", "number", number)
        numbered_upsert(
            imp,
            "service_tickets",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"ticket {number}",
            terminal_statuses=("closed",),
        )

    imp._each("service_tickets", rows, handle)


# Ticket-message import and first-response coherence live in
# ``servicedesk_import_messages`` (split for size); re-exported
# here so snapshot import sees one service-desk handler module.
from frostline.servicedesk_import_messages import (  # noqa: E402
    _ALL_ROLES,  # noqa: F401
    _MESSAGE_KINDS,  # noqa: F401
    import_service_ticket_messages,  # noqa: F401
)
from frostline.servicedesk_import_messages import (  # noqa: E402
    validate_servicedesk_coherence as validate_servicedesk_coherence,  # noqa: PLC0414
)
