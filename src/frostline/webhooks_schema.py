"""Schema for outbound webhook subscriptions and their delivery log.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`WEBHOOKS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.webhooks_schema import WEBHOOKS_DDL

    _DDL = (..., WEBHOOKS_DDL)

Until that lands, :func:`apply_webhooks_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_webhooks_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``audit_log``.

Model notes:

- A subscription is one operator-registered endpoint that wants to
  hear about domain events. Events are named by the audit action
  that recorded them (``invoice.issued``, ``lot.moved``), and a
  subscription lists the action *prefixes* it cares about as a
  comma-joined set on the row (``invoice,lot``), or ``*`` for
  everything. The set is small and operator-managed, so it lives on
  the row like portal token scopes rather than in a join table.
- The signing secret is shown exactly once, at creation or
  rotation. At rest only its SHA-256 hash is stored; the
  ``secret_prefix`` column holds the first twelve hex digits of
  that hash as a non-secret fingerprint so operators can tell
  secrets apart. Signatures
  are HMAC-SHA256 keyed by that digest (see ``webhooks.sign_payload``),
  so the plaintext never needs to be kept to sign deliveries.
- Pausing is a status flip, never a delete: queued deliveries stay
  queued and the log keeps pointing at a real subscription.
- ``webhook_deliveries`` is the outbox: one row per event per
  matching subscription, carrying the exact payload bytes that will
  be sent (stored as canonical JSON text) so a retry sends the same
  body the first attempt did. ``status`` walks
  ``pending -> delivered`` or, after the attempt budget is spent,
  ``pending -> failed``. ``next_attempt_at`` is when a pending row
  becomes due; the empty string means "due now" for a fresh row and
  "no longer scheduled" once delivered or failed.
- ``webhook_delivery_attempts`` is append-only evidence: every HTTP
  attempt lands there with its status code or transport error, so
  "did the receiver ever see it, and what did it answer" is
  answerable months later. Application code never updates or
  deletes attempt rows.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

WEBHOOKS_DDL = """
CREATE TABLE webhook_subscriptions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    url TEXT NOT NULL,
    secret_prefix TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    event_prefixes TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (event_prefixes <> ''),
    CHECK (length(secret_hash) = 64)
);
CREATE INDEX idx_webhook_subscriptions_status
    ON webhook_subscriptions(status);

CREATE TABLE webhook_deliveries (
    id INTEGER PRIMARY KEY,
    subscription_id INTEGER NOT NULL REFERENCES webhook_subscriptions(id),
    event_type TEXT NOT NULL,
    entity TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'delivered', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at TEXT NOT NULL DEFAULT '',
    last_attempt_at TEXT NOT NULL DEFAULT '',
    last_status_code INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    delivered_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'delivered' OR delivered_at <> ''),
    CHECK (status = 'pending' OR next_attempt_at = '')
);
CREATE INDEX idx_webhook_deliveries_due
    ON webhook_deliveries(status, next_attempt_at);
CREATE INDEX idx_webhook_deliveries_subscription
    ON webhook_deliveries(subscription_id, status, created_at);

CREATE TABLE webhook_delivery_attempts (
    id INTEGER PRIMARY KEY,
    delivery_id INTEGER NOT NULL REFERENCES webhook_deliveries(id),
    attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
    outcome TEXT NOT NULL CHECK (outcome IN ('delivered', 'failed')),
    status_code INTEGER,
    error TEXT NOT NULL DEFAULT '',
    attempted_at TEXT NOT NULL,
    UNIQUE (delivery_id, attempt_no),
    CHECK (outcome <> 'failed' OR error <> '' OR status_code IS NOT NULL)
);
CREATE INDEX idx_webhook_attempts_delivery
    ON webhook_delivery_attempts(delivery_id, attempt_no);
"""

WEBHOOKS_TABLES: tuple[str, ...] = (
    "webhook_subscriptions",
    "webhook_deliveries",
    "webhook_delivery_attempts",
)


apply_webhooks_schema, webhooks_present, require_webhooks_schema = schema_functions(
    name="webhooks",
    label="webhooks",
    table_label="webhook",
    tables=WEBHOOKS_TABLES,
    ddl=WEBHOOKS_DDL,
    missing=(
        "webhook tables are missing from this database; "
        "upgrade Frostline so the webhooks migration runs"
    ),
    plural=True,
)
