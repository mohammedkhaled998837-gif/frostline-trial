"""Operator accounts, password login, and bearer sessions.

Operators are the named humans who run the warehouse. Each account
has a role -- ``admin`` over ``operator`` over ``viewer`` -- and a
password stored only as a PBKDF2-HMAC-SHA256 digest (600,000
iterations, per-account salt, stdlib only). A successful login
issues a session token (``fls_`` plus 32 random bytes) shown
exactly once; only its SHA-256 hash and a short prefix are stored,
the same contract as API keys and portal tokens. Account
administration lives in :mod:`frostline.sessions_accounts`,
password login in :mod:`frostline.sessions_login`, and session
judgement in :mod:`frostline.sessions_verify`, all re-exported
here; shared helpers are in :mod:`frostline.sessions_common`.

The security rules live here, not with callers:

- :func:`login` never raises for bad credentials. An unknown
  username, a wrong password, a disabled account, and a locked
  account are normal outcomes, returned as ``ok: False`` with a
  machine-readable ``reason``; unknown usernames still pay one
  PBKDF2 verification against a dummy digest so timing does not
  reveal which names exist. Malformed *arguments* (a non-string
  password, a naive timestamp) are typed validation errors.
- Site security policy (no law or standard sets these numbers):
  passwords are at least ten characters, and five consecutive
  failures lock the account for fifteen minutes.
  Attempts during the lock are logged but neither extend it nor
  count, so an attacker cannot keep a victim locked out forever;
  a success, an expired lock, or an admin unlock resets the count.
- Every login presentation lands in the append-only
  ``login_attempts`` audit, including attempts against usernames
  that do not exist. Account lifecycle changes and lockouts are
  audited in the main trail as ``operator.*``.
- Sessions expire after the lifetime the operator states at
  login (no default; the site-policy maximum is 720 hours), judge
  the operator's *current* status and role at verification, and
  are all revoked when the password changes or the account is
  disabled. Digests
  are compared in constant time, inside ``BEGIN IMMEDIATE``
  transactions so counters and stamps move together.
"""

from __future__ import annotations

from frostline.sessions_accounts import (
    change_password,
    create_operator,
    disable_operator,
    enable_operator,
    get_operator,
    list_operators,
    reset_password,
    set_role,
    unlock_operator,
)
from frostline.sessions_common import (
    LOCKOUT_MINUTES,
    MAX_FAILED_ATTEMPTS,
    OPERATOR_STATUSES,
    ROLES,
    SESSION_STATUSES,
    SESSION_TOKEN_PREFIX,
)

__all__ = [
    "LOCKOUT_MINUTES",
    "MAX_FAILED_ATTEMPTS",
    "OPERATOR_STATUSES",
    "ROLES",
    "SESSION_STATUSES",
    "SESSION_TOKEN_PREFIX",
    "change_password",
    "create_operator",
    "disable_operator",
    "enable_operator",
    "get_operator",
    "list_operators",
    "list_sessions",
    "login",
    "login_history",
    "logout",
    "reset_password",
    "revoke_session",
    "set_role",
    "unlock_operator",
    "verify_session",
]


# Password login lives in sessions_login; re-exported here so
# existing imports through this module keep working unchanged.
from frostline.sessions_login import (  # noqa: F401
    _audit,
    _deny_login,
    _log_attempt,
    login,
)

# Session judgement lives in sessions_verify; re-exported here so
# existing imports through this module keep working unchanged.
from frostline.sessions_verify import (
    list_sessions,
    login_history,
    logout,
    revoke_session,
    verify_session,
)
