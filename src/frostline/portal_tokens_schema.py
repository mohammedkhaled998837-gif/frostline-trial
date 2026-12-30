"""Schema for customer portal access tokens and their access log.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`PORTAL_TOKENS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.portal_tokens_schema import PORTAL_TOKENS_DDL

    _DDL = (..., PORTAL_TOKENS_DDL)

Until that lands, :func:`apply_portal_tokens_schema` creates the
tables directly (that is how the tests build their databases), and
service entry points call :func:`require_portal_tokens_schema` so an
older database fails with a typed error instead of a raw sqlite
message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``customers``.

Model notes:

- A token is a bearer credential a customer presents to fetch portal
  material (statement packs, invoices, SLA bundles) without an
  operator in the loop. The plaintext is shown exactly once, at
  creation; at rest only its SHA-256 hash is stored, plus a short
  non-secret prefix so operators can tell tokens apart in listings
  and logs. A leaked database therefore does not leak usable tokens.
- Scopes are a comma-joined, sorted subset of
  ``statements,invoices,sla`` stored on the token row: the set is
  tiny and fixed, and keeping it on the row means verification is
  one indexed lookup with no join.
- Expiry is a timestamp; the empty string means "does not expire".
  Revocation is a status flip with actor/reason stamps, never a
  delete, so the access log keeps pointing at a real token.
- ``portal_access_log`` is append-only evidence: every verification
  attempt lands there, granted or denied, including attempts with a
  token that matches nothing (``token_id``/``customer_id`` NULL).
  Application code never updates or deletes log rows.
- ``portal_token_usage`` is the per-token, per-UTC-day counter of
  granted requests that the daily rate limit is judged against. It
  is a counter table rather than a COUNT over the log so the check
  stays O(1) however long the log grows; the log remains the audit
  record the counter can be reconciled against.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet"; the usage day is a plain ``YYYY-MM-DD`` date.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

PORTAL_TOKENS_DDL = """
CREATE TABLE portal_tokens (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    label TEXT NOT NULL DEFAULT '',
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'revoked')),
    daily_limit INTEGER NOT NULL DEFAULT 1000
        CHECK (daily_limit BETWEEN 1 AND 1000000),
    expires_at TEXT NOT NULL DEFAULT '',
    last_used_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    revoked_at TEXT NOT NULL DEFAULT '',
    revoked_by TEXT NOT NULL DEFAULT '',
    revoke_reason TEXT NOT NULL DEFAULT '',
    CHECK (scopes <> ''),
    CHECK (length(token_hash) = 64),
    CHECK (status <> 'revoked' OR revoked_at <> '')
);
CREATE INDEX idx_portal_tokens_customer
    ON portal_tokens(customer_id, status);
CREATE INDEX idx_portal_tokens_expiry
    ON portal_tokens(status, expires_at);

CREATE TABLE portal_access_log (
    id INTEGER PRIMARY KEY,
    token_id INTEGER REFERENCES portal_tokens(id),
    customer_id INTEGER REFERENCES customers(id),
    scope TEXT NOT NULL DEFAULT '',
    resource TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL CHECK (outcome IN ('granted', 'denied')),
    reason TEXT NOT NULL DEFAULT '',
    accessed_at TEXT NOT NULL,
    CHECK (outcome <> 'denied' OR reason <> '')
);
CREATE INDEX idx_portal_access_token
    ON portal_access_log(token_id, accessed_at);
CREATE INDEX idx_portal_access_customer
    ON portal_access_log(customer_id, accessed_at);
CREATE INDEX idx_portal_access_outcome
    ON portal_access_log(outcome, accessed_at);

CREATE TABLE portal_token_usage (
    token_id INTEGER NOT NULL REFERENCES portal_tokens(id),
    usage_date TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    PRIMARY KEY (token_id, usage_date)
);
"""

PORTAL_TOKENS_TABLES: tuple[str, ...] = (
    "portal_tokens",
    "portal_access_log",
    "portal_token_usage",
)


apply_portal_tokens_schema, portal_tokens_present, require_portal_tokens_schema = schema_functions(
    name="portal_tokens",
    label="portal tokens",
    table_label="portal token",
    tables=PORTAL_TOKENS_TABLES,
    ddl=PORTAL_TOKENS_DDL,
    missing=(
        "portal token tables are missing from this database; "
        "upgrade Frostline so the portal tokens migration runs"
    ),
    plural=True,
)
