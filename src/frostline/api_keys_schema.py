"""Schema for integration API keys.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`API_KEYS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.api_keys_schema import API_KEYS_DDL

    _DDL = (..., API_KEYS_DDL)

Until that lands, :func:`apply_api_keys_schema` creates the table
directly (that is how the tests build their databases), and service
entry points call :func:`require_api_keys_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only a new table and its indexes are created; nothing existing is
altered, so the script is safe on any database.

Model notes:

- An API key is a bearer credential an external integration (a WMS
  sync, a reporting job, a customer EDI bridge) presents to act on
  the warehouse without an operator session. The plaintext is shown
  exactly once, at creation; at rest only its SHA-256 hash is
  stored, plus a short non-secret prefix so operators can tell keys
  apart in listings. A leaked database therefore does not leak
  usable keys.
- Each key has a unique operator-chosen name (``wms-sync``,
  ``nightly-reports``). Names are unique case-insensitively and are
  never recycled, even after revocation, so audit history naming a
  key stays unambiguous.
- Scopes are a comma-joined subset of ``read,write,admin`` stored
  on the key row in that canonical order. The scopes form a
  hierarchy -- ``admin`` implies ``write`` implies ``read`` -- which
  verification judges; the row records only what was granted.
- Expiry is a timestamp; the empty string means "does not expire".
  Revocation is a status flip with actor/reason stamps, never a
  delete.
- ``usage_count`` and ``last_used_at`` are the running evidence of
  granted verifications: how often the key has been used, and when
  most recently. Denied presentations change neither.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

API_KEYS_DDL = """
CREATE TABLE api_keys (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'revoked')),
    expires_at TEXT NOT NULL DEFAULT '',
    last_used_at TEXT NOT NULL DEFAULT '',
    usage_count INTEGER NOT NULL DEFAULT 0 CHECK (usage_count >= 0),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    revoked_at TEXT NOT NULL DEFAULT '',
    revoked_by TEXT NOT NULL DEFAULT '',
    revoke_reason TEXT NOT NULL DEFAULT '',
    CHECK (name <> ''),
    CHECK (scopes <> ''),
    CHECK (length(key_hash) = 64),
    CHECK (status <> 'revoked' OR revoked_at <> '')
);
CREATE UNIQUE INDEX idx_api_keys_name
    ON api_keys(name COLLATE NOCASE);
CREATE INDEX idx_api_keys_status_expiry
    ON api_keys(status, expires_at);
"""

API_KEYS_TABLES: tuple[str, ...] = ("api_keys",)


apply_api_keys_schema, api_keys_present, require_api_keys_schema = schema_functions(
    name="api_keys",
    label="api keys",
    table_label="API key",
    tables=API_KEYS_TABLES,
    ddl=API_KEYS_DDL,
    missing=(
        "api key tables are missing from this database; "
        "upgrade Frostline so the api keys migration runs"
    ),
)
