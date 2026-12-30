"""Schema for the customer service desk (support tickets).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`SERVICEDESK_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.servicedesk_schema import SERVICEDESK_DDL

    MIGRATION_N = SERVICEDESK_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_servicedesk_schema` creates the
tables directly (that is how the tests build their databases), and
service entry points call :func:`require_servicedesk_schema` so an
older database fails with a typed error instead of a raw sqlite
message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``customers``.

Model notes:

- A ticket is one customer conversation: who raised it, what it is
  about (category and priority), who owns it, and where it stands
  in the ``open`` -> ``in_progress`` -> ``waiting`` -> ``resolved``
  -> ``closed`` workflow. Resolved and closed tickets can reopen;
  the reopen count is kept because it is the honest signal that a
  resolution did not stick.
- SLA targets live in ``service_sla_policies``, one row per
  priority, seeded with the defaults below and editable afterwards.
  A ticket snapshots its response and resolution deadlines at
  creation (and when its priority changes), so editing a policy
  never rewrites the promise made on a ticket already in flight.
  Deadlines are plain elapsed minutes from opening; business-hour
  calendars are deliberately out of scope and the reports say so.
- Messages are append-only. ``public`` messages are the customer
  conversation, ``internal`` ones are agent notes the customer
  never sees, and ``system`` ones are the lifecycle entries the
  workflow writes itself. The first public agent message stamps
  ``first_response_at``; internal notes do not count as a response.
- CSAT is recorded once, after resolution, as a 1-5 score with an
  optional comment.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

SERVICEDESK_DDL = """
CREATE TABLE service_sla_policies (
    priority TEXT PRIMARY KEY
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    response_minutes INTEGER NOT NULL CHECK (response_minutes > 0),
    resolution_minutes INTEGER NOT NULL CHECK (resolution_minutes > 0),
    updated_at TEXT NOT NULL
);
INSERT INTO service_sla_policies
    (priority, response_minutes, resolution_minutes, updated_at) VALUES
    ('urgent', 30, 240, '1970-01-01T00:00:00Z'),
    ('high', 120, 480, '1970-01-01T00:00:00Z'),
    ('normal', 480, 1440, '1970-01-01T00:00:00Z'),
    ('low', 1440, 4320, '1970-01-01T00:00:00Z');

CREATE TABLE service_tickets (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    category TEXT NOT NULL DEFAULT 'other'
        CHECK (category IN ('billing', 'delivery', 'stock', 'quality',
                            'temperature', 'access', 'other')),
    priority TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'waiting',
                          'resolved', 'closed')),
    subject TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'email'
        CHECK (channel IN ('email', 'phone', 'portal', 'internal')),
    requester_name TEXT NOT NULL DEFAULT '',
    requester_email TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT '',
    opened_at TEXT NOT NULL,
    first_response_at TEXT NOT NULL DEFAULT '',
    response_due_at TEXT NOT NULL,
    resolution_due_at TEXT NOT NULL,
    resolved_at TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    reopened_count INTEGER NOT NULL DEFAULT 0 CHECK (reopened_count >= 0),
    csat_score INTEGER CHECK (csat_score IS NULL OR csat_score BETWEEN 1 AND 5),
    csat_comment TEXT NOT NULL DEFAULT '',
    csat_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'resolved' OR resolved_at <> ''),
    CHECK (status <> 'closed' OR closed_at <> ''),
    CHECK (csat_score IS NULL OR csat_at <> '')
);
CREATE INDEX idx_service_tickets_status_priority
    ON service_tickets(status, priority);
CREATE INDEX idx_service_tickets_customer
    ON service_tickets(customer_id, status);
CREATE INDEX idx_service_tickets_assignee
    ON service_tickets(assignee, status);
CREATE INDEX idx_service_tickets_opened
    ON service_tickets(opened_at);

CREATE TABLE service_ticket_messages (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES service_tickets(id),
    kind TEXT NOT NULL DEFAULT 'public'
        CHECK (kind IN ('public', 'internal', 'system')),
    author_role TEXT NOT NULL DEFAULT 'agent'
        CHECK (author_role IN ('agent', 'customer', 'system')),
    author TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    entry_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_service_ticket_messages_ticket
    ON service_ticket_messages(ticket_id, entry_at, id);
"""

SERVICEDESK_TABLES: tuple[str, ...] = (
    "service_sla_policies",
    "service_tickets",
    "service_ticket_messages",
)


apply_servicedesk_schema, servicedesk_present, require_servicedesk_schema = schema_functions(
    name="servicedesk",
    label="service desk",
    table_label="service desk",
    tables=SERVICEDESK_TABLES,
    ddl=SERVICEDESK_DDL,
    missing=(
        "service desk tables are missing from this database; "
        "upgrade Frostline so the service desk migration runs"
    ),
    plural=True,
)
