"""Schema for operator accounts, login sessions, and login audit.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`SESSIONS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.sessions_schema import SESSIONS_DDL

    _DDL = (..., SESSIONS_DDL)

Until that lands, :func:`apply_sessions_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_sessions_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and their indexes are created; nothing existing is
altered, so the script is safe on any database.

Model notes:

- An operator is a named human account (``sam.reed``) with a role --
  ``admin`` over ``operator`` over ``viewer`` -- and a password
  stored only as a PBKDF2-HMAC-SHA256 digest string
  (``pbkdf2_sha256$iterations$salt$hash``, base64 parts). Usernames
  are stored lower-case, unique case-insensitively, and never
  recycled, even after the account is disabled, so audit history
  naming an operator stays unambiguous. Disabling is a status flip
  with actor/reason stamps, never a delete.
- ``failed_attempts`` counts consecutive failed logins and
  ``locked_until`` is the moment a lockout lifts; both live on the
  operator row so the login judgement is one row read inside one
  transaction.
- A session is a bearer token (``fls_`` plus random bytes) issued
  at login and shown exactly once. Only its SHA-256 hash and a
  short non-secret prefix are stored, like API keys and portal
  tokens. Sessions expire, can be revoked one by one, and are all
  revoked when the password changes or the account is disabled.
- ``login_attempts`` is the append-only login audit: every login
  presentation, granted or denied, with the username as presented
  (cleaned), the outcome, and the denial reason. Attempts against
  unknown usernames record a NULL operator, so credential-stuffing
  against names that do not exist is still visible.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

SESSIONS_DDL = """
CREATE TABLE operators (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'operator'
        CHECK (role IN ('admin', 'operator', 'viewer')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disabled')),
    password_hash TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    locked_until TEXT NOT NULL DEFAULT '',
    last_login_at TEXT NOT NULL DEFAULT '',
    password_changed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    disabled_at TEXT NOT NULL DEFAULT '',
    disabled_by TEXT NOT NULL DEFAULT '',
    disable_reason TEXT NOT NULL DEFAULT '',
    CHECK (username <> ''),
    CHECK (password_hash <> ''),
    CHECK (status <> 'disabled' OR disabled_at <> '')
);
CREATE UNIQUE INDEX idx_operators_username
    ON operators(username COLLATE NOCASE);
CREATE INDEX idx_operators_status_role
    ON operators(status, role);
CREATE TABLE operator_sessions (
    id INTEGER PRIMARY KEY,
    operator_id INTEGER NOT NULL REFERENCES operators(id),
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'revoked')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL DEFAULT '',
    revoked_at TEXT NOT NULL DEFAULT '',
    revoked_by TEXT NOT NULL DEFAULT '',
    revoke_reason TEXT NOT NULL DEFAULT '',
    CHECK (length(token_hash) = 64),
    CHECK (expires_at > created_at),
    CHECK (status <> 'revoked' OR revoked_at <> '')
);
CREATE INDEX idx_operator_sessions_operator
    ON operator_sessions(operator_id, status, expires_at);
CREATE TABLE login_attempts (
    id INTEGER PRIMARY KEY,
    operator_id INTEGER REFERENCES operators(id),
    username TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'denied')),
    reason TEXT NOT NULL DEFAULT '',
    attempted_at TEXT NOT NULL,
    CHECK (outcome <> 'success' OR reason = ''),
    CHECK (outcome <> 'denied' OR reason <> '')
);
CREATE INDEX idx_login_attempts_username
    ON login_attempts(username, attempted_at);
CREATE INDEX idx_login_attempts_operator
    ON login_attempts(operator_id, attempted_at);
"""

SESSIONS_TABLES: tuple[str, ...] = ("operators", "operator_sessions", "login_attempts")


apply_sessions_schema, sessions_present, require_sessions_schema = schema_functions(
    name="sessions",
    label="sessions",
    table_label="operator/session",
    tables=SESSIONS_TABLES,
    ddl=SESSIONS_DDL,
    missing=(
        "operator session tables are missing from this database; "
        "upgrade Frostline so the sessions migration runs"
    ),
    plural=True,
)
