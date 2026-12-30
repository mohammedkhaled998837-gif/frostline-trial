"""CLI group: servicedesk (customer support tickets).

Examples:
    frostline servicedesk create ACME "Pallet count mismatch on INV-9" \\
        --category billing --priority high --requester-name "Jo" \\
        --requester-email jo@acme.example
    frostline servicedesk assign TKT-2026-0001 sam
    frostline servicedesk reply TKT-2026-0001 "Checking the count now" \\
        --author sam
    frostline servicedesk note TKT-2026-0001 "Gate log shows 41, not 42"
    frostline servicedesk resolve TKT-2026-0001 --note "Credit issued"
    frostline servicedesk csat TKT-2026-0001 5 --comment "Fast fix"
    frostline servicedesk sla list
    frostline servicedesk report breaches
    frostline servicedesk report stats --from 2026-12-01 --to 2026-12-31

Deadlines come from the priority's SLA policy and are stamped on
the ticket; the first public agent reply is the first response,
internal notes never count.
"""

from __future__ import annotations

from typing import Any

from frostline import servicedesk, servicedesk_reports
from frostline.command_common import (
    document_handler,
    group,
    leaf,
    list_handler,
    report_handler,
    result_handler,
)
from frostline.servicedesk_common import CATEGORIES, CHANNELS, PRIORITIES, STATUSES

TICKET_COLUMNS = [
    "number",
    "customer_code",
    "category",
    "priority",
    "status",
    "subject",
    "assignee",
    "opened_at",
    "resolution_due_at",
]
MESSAGE_COLUMNS = ["entry_at", "kind", "author_role", "author", "body"]
POLICY_COLUMNS = ["priority", "response_minutes", "resolution_minutes", "updated_at"]
BREACH_COLUMNS = [
    "number",
    "customer_code",
    "priority",
    "status",
    "assignee",
    "response_due_at",
    "resolution_due_at",
    "minutes_overdue",
]


_create = result_handler(
    servicedesk.create_ticket,
    [
        ("customer_code", "customer"),
        ("subject", "subject"),
        ("category", "category"),
        ("priority", "priority"),
        ("description", "description"),
        ("channel", "channel"),
        ("requester_name", "requester_name"),
        ("requester_email", "requester_email"),
        ("assignee", "assignee"),
        ("opened_at", "opened_at"),
    ],
)
_list = list_handler(
    servicedesk.list_tickets,
    TICKET_COLUMNS,
    [
        ("status", "status"),
        ("category", "category"),
        ("priority", "priority"),
        ("customer_code", "customer"),
        ("assignee", "assignee"),
        ("search", "search"),
        ("limit", "limit"),
    ],
)
_show = document_handler(
    servicedesk.get_ticket,
    positional=("number",),
    exclude=("messages",),
    sections=(("Messages", "messages", MESSAGE_COLUMNS),),
)
_assign = result_handler(
    servicedesk.assign_ticket, [("assignee", "assignee")], positional=("number",)
)
_priority = result_handler(
    servicedesk.set_priority, [("priority", "priority")], positional=("number",)
)


_reply = result_handler(
    servicedesk.add_message,
    [("body", "body"), ("author", "author"), ("author_role", "role"), ("entry_at", "at")],
    positional=("number",),
    fixed={"kind": "public"},
)
_note = result_handler(
    servicedesk.add_message,
    [("body", "body"), ("author", "author"), ("entry_at", "at")],
    positional=("number",),
    fixed={"kind": "internal", "author_role": "agent"},
)
_start = result_handler(servicedesk.start_ticket, positional=("number",))
_wait = result_handler(servicedesk.wait_ticket, positional=("number",))
_resolve = result_handler(
    servicedesk.resolve_ticket,
    [("resolution_note", "note"), ("resolved_at", "at")],
    positional=("number",),
)
_close = result_handler(servicedesk.close_ticket, positional=("number",))
_reopen = result_handler(servicedesk.reopen_ticket, [("reason", "reason")], positional=("number",))
_csat = result_handler(
    servicedesk.record_csat,
    [("score", "score"), ("comment", "comment")],
    positional=("number",),
)


_sla_list = list_handler(servicedesk.list_sla_policies, POLICY_COLUMNS)
_sla_set = result_handler(
    servicedesk.set_sla_policy,
    [("response_minutes", "response_minutes"), ("resolution_minutes", "resolution_minutes")],
    positional=("priority",),
)
_report_breaches = report_handler(
    servicedesk_reports.sla_breach_report,
    BREACH_COLUMNS,
    rows_key="breaches",
    filters=[("as_of", "as_of")],
)
_report_stats = result_handler(
    servicedesk_reports.servicedesk_stats,
    [("period_start", "period_from"), ("period_end", "period_to")],
    actor=False,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "servicedesk", "customer support tickets")
    _register_tickets(leaves)
    sla = group(leaves, "sla", "SLA targets by priority")
    leaf(sla, "list", "show the SLA target for every priority", _sla_list)
    sla_set = leaf(sla, "set", "change one priority's SLA targets", _sla_set)
    sla_set.add_argument("priority", choices=PRIORITIES)
    sla_set.add_argument("--response-minutes", type=int, required=True)
    sla_set.add_argument("--resolution-minutes", type=int, required=True)
    report = group(leaves, "report", "SLA breaches and service statistics")
    breaches = leaf(report, "breaches", "tickets past an SLA deadline", _report_breaches)
    breaches.add_argument("--as-of", help="judge as of this UTC ISO time (default: now)")
    stats = leaf(report, "stats", "volumes, response/resolution and CSAT", _report_stats)
    stats.add_argument("--from", dest="period_from", required=True, help="period start YYYY-MM-DD")
    stats.add_argument("--to", dest="period_to", required=True, help="period end YYYY-MM-DD")


def _register_tickets(leaves: Any) -> None:
    create = leaf(leaves, "create", "open a support ticket", _create)
    create.add_argument("customer", help="customer code")
    create.add_argument("subject")
    create.add_argument("--category", choices=CATEGORIES, default="other")
    create.add_argument("--priority", choices=PRIORITIES, default="normal")
    create.add_argument("--description", default="")
    create.add_argument("--channel", choices=CHANNELS, default="email")
    create.add_argument("--requester-name", default="")
    create.add_argument("--requester-email", default="")
    create.add_argument("--assignee", default="", help="assigning starts the ticket")
    create.add_argument("--opened-at", help="when it was raised, UTC ISO (default: now)")
    listing = leaf(leaves, "list", "list tickets", _list)
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--priority", choices=PRIORITIES)
    listing.add_argument("--customer")
    listing.add_argument("--assignee")
    listing.add_argument("--search", help="match number, subject, or description")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(leaves, "show", "show a ticket with its thread", _show)
    show.add_argument("number")
    _register_ticket_actions(leaves)


def _register_ticket_actions(leaves: Any) -> None:
    assign = leaf(leaves, "assign", "assign or unassign a ticket", _assign)
    assign.add_argument("number")
    assign.add_argument("assignee", help="agent name; empty string unassigns")
    priority = leaf(leaves, "priority", "change priority and recompute deadlines", _priority)
    priority.add_argument("number")
    priority.add_argument("priority", choices=PRIORITIES)
    reply = leaf(leaves, "reply", "add a public message to the thread", _reply)
    reply.add_argument("number")
    reply.add_argument("body")
    reply.add_argument("--author", default="")
    reply.add_argument("--role", choices=("agent", "customer"), default="agent")
    reply.add_argument("--at", help="message time, UTC ISO (default: now)")
    note = leaf(leaves, "note", "add an internal agent note", _note)
    note.add_argument("number")
    note.add_argument("body")
    note.add_argument("--author", default="")
    note.add_argument("--at", help="note time, UTC ISO (default: now)")
    for name, help_text, handler in (
        ("start", "start work on an open or waiting ticket", _start),
        ("wait", "park a ticket while waiting on the customer", _wait),
        ("close", "close a resolved ticket", _close),
    ):
        command = leaf(leaves, name, help_text, handler)
        command.add_argument("number")
    resolve = leaf(leaves, "resolve", "resolve an active ticket", _resolve)
    resolve.add_argument("number")
    resolve.add_argument("--note", default="", help="resolution note")
    resolve.add_argument("--at", help="resolution time, UTC ISO (default: now)")
    reopen = leaf(leaves, "reopen", "reopen a resolved or closed ticket", _reopen)
    reopen.add_argument("number")
    reopen.add_argument("--reason", default="")
    csat = leaf(leaves, "csat", "record the customer's 1-5 satisfaction score", _csat)
    csat.add_argument("number")
    csat.add_argument("score", type=int)
    csat.add_argument("--comment", default="")
