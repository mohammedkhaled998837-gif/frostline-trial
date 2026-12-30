"""Operator and feature-flag handlers for snapshot import (version 19).

Operator passwords and session tokens are credentials, so a
snapshot carries metadata only: no hash is exported, a row that
tries to smuggle one (``password`` / ``password_hash`` /
``session_token`` / ``token_hash``, or a token lookalike in free
text) is refused, and restored records carry deterministic
unusable hash markers. An operator restores disabled -- its
record, role, lockout, and login stamps intact, but nobody can
sign in until an admin resets the password and re-enables it --
and a session restores dead (revoked), however live it was when
exported. Updating an existing record never touches a real
stored hash, so reconciling against the live database cannot
kill a working password or session; a marker record stays
disabled/dead under update until the credential is reissued
through the service. ``doctor`` warns while a marker remains.

Login attempts are an append-only ledger, consumed
one-for-one identical like retention sweeps, so identical rows
in one document stay two rows and recorded history can never
be rewritten. Feature-flag handlers live in
:mod:`frostline.interchange_import_flags`, sharing the row
helpers here.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.flags_evaluate import clean_key
from frostline.interchange_import_common import (
    _int,
    _opt_timestamp,
    _pick_candidate,
    _required_timestamp,
    _text,
)
from frostline.sessions_common import (
    MAX_FAILED_ATTEMPTS,
    MAX_SESSION_HOURS,
    OPERATOR_STATUSES,
    ROLES,
    SESSION_STATUSES,
    clean_username,
)
from frostline.timeutil import parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_non_negative_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

# A restored record's hash marker: for sessions 64 characters to
# satisfy the column check, but carrying non-hex letters so it
# can never equal the SHA-256 hex digest verification computes;
# for operators it is not a PBKDF2 digest string at all, so no
# password can ever match it. Both derive from the record
# identity so re-imports converge. Doctor counts these markers.
RESTORED_HASH_PREFIX = "snapshot-restored-"
RESTORED_BY = "snapshot-restore"
_TOKEN_PREFIX = re.compile(r"fls_[A-Za-z0-9_-]{8}")
_TOKEN_LOOKALIKE = re.compile(r"fls_[A-Za-z0-9_-]{8,}")
_PASSWORD_LOOKALIKE = re.compile(r"pbkdf2_sha256\$\d+\$")
_LOGIN_REASONS = ("unknown_user", "bad_password", "disabled", "locked")
_SESSION_FIELDS = (
    "token_prefix",
    "status",
    "created_at",
    "expires_at",
    "last_seen_at",
    "revoked_at",
    "revoked_by",
    "revoke_reason",
)


def _marker(identity: str) -> str:
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return RESTORED_HASH_PREFIX + digest[: 64 - len(RESTORED_HASH_PREFIX)]


def _refuse_smuggled(row: dict[str, Any], fields: tuple[str, ...], label: str) -> None:
    for field in fields:
        if field in row:
            raise ValidationError(
                f"{label} rows must not carry {field}; snapshots "
                "restore metadata only, never credential material"
            )


def _free(row: dict[str, Any], field: str, *, max_length: int) -> str:
    cleaned = optional_text(_text(row, field), field=field, max_length=max_length)
    if _TOKEN_LOOKALIKE.search(cleaned) or _PASSWORD_LOOKALIKE.search(cleaned):
        raise ValidationError(
            f"{field} carries what looks like a credential; "
            "snapshots never carry credential material"
        )
    return cleaned


def _username(row: dict[str, Any], field: str = "username") -> str:
    raw = _text(row, field)
    cleaned = clean_username(raw)
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _flag_key(row: dict[str, Any], field: str = "flag_key") -> str:
    raw = _text(row, field)
    cleaned = clean_key(raw)
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _operator(imp: _Importer, username: str) -> Any:
    row = imp.conn.execute(
        "SELECT id, created_at FROM operators WHERE username = ?", (username,)
    ).fetchone()
    if row is None:
        raise NotFoundError("operator", username)
    return row


def _flag_row(imp: _Importer, key: str) -> Any:
    row = imp.conn.execute(
        "SELECT id, created_at FROM feature_flags WHERE key = ? COLLATE NOCASE", (key,)
    ).fetchone()
    if row is None:
        raise NotFoundError("feature flag", key)
    return row


def _operator_values(row: dict[str, Any]) -> tuple[Any, ...]:
    _refuse_smuggled(row, ("password", "password_hash"), "operator")
    username = _username(row)
    label = f"operator {username}"
    status = require_choice(
        _text(row, "status", default="active"), OPERATOR_STATUSES, field="status"
    )
    failed = require_non_negative_int(_int(row, "failed_attempts"), field="failed_attempts")
    locked_until = _opt_timestamp(row, "locked_until")
    last_login = _opt_timestamp(row, "last_login_at")
    password_changed = _required_timestamp(row, "password_changed_at")
    created = _required_timestamp(row, "created_at")
    disabled_at = _opt_timestamp(row, "disabled_at")
    disabled_by = _free(row, "disabled_by", max_length=80)
    disable_reason = _free(row, "disable_reason", max_length=500)
    if bool(locked_until) != (failed >= MAX_FAILED_ATTEMPTS):
        raise ValidationError(
            f"{label} lockout evidence disagrees: {failed} failed "
            f"attempt(s) with locked_until {locked_until!r}"
        )
    for field, stamp in (
        ("locked_until", locked_until),
        ("last_login_at", last_login),
        ("password_changed_at", password_changed),
        ("disabled_at", disabled_at),
    ):
        if stamp and stamp < created:
            raise ValidationError(f"{label} {field} {stamp} is before its creation {created}")
    if status == "disabled" and not disabled_at:
        raise ValidationError(f"{label} is disabled but has no disabled_at")
    if status == "active" and (disabled_at or disabled_by or disable_reason):
        raise ValidationError(f"{label} is active but carries disable stamps")
    if last_login and disabled_at and last_login > disabled_at:
        raise ValidationError(f"{label} signed in at {last_login}, after being disabled")
    return (
        username,
        _free(row, "display_name", max_length=120),
        require_choice(_text(row, "role"), ROLES, field="role"),
        status,
        failed,
        locked_until,
        last_login,
        password_changed,
        created,
        _free(row, "created_by", max_length=80),
        disabled_at,
        disabled_by,
        disable_reason,
    )


def import_operators(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _operator_values(row)
        username, created = str(values[0]), str(values[8])
        existing_row = imp.conn.execute(
            "SELECT id, password_hash FROM operators WHERE username = ? COLLATE NOCASE",
            (username,),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        # Restored disabled under a marker; a live record with a
        # real hash reconciles exactly and keeps its password.
        marker = _marker(f"operator|{username}|{created}")
        restored = values
        if values[3] == "active":
            disabled_at = max(created, str(values[6]), str(values[7]))
            restored = (
                *values[:3],
                "disabled",
                *values[4:10],
                disabled_at,
                RESTORED_BY,
                "password not restored; reset it before enabling",
            )
        if existing_row is not None and not str(existing_row["password_hash"]).startswith(
            RESTORED_HASH_PREFIX
        ):
            update_values, update_hash = values, str(existing_row["password_hash"])
        else:
            update_values, update_hash = restored, marker
        imp.upsert(
            "operators",
            username,
            existing,
            insert_sql=(
                "INSERT INTO operators (username, display_name, role, "
                "status, failed_attempts, locked_until, last_login_at, "
                "password_changed_at, created_at, created_by, "
                "disabled_at, disabled_by, disable_reason, "
                "password_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?)"
            ),
            insert_params=(*restored, marker),
            update_sql=(
                "UPDATE operators SET username = ?, display_name = ?, "
                "role = ?, status = ?, failed_attempts = ?, "
                "locked_until = ?, last_login_at = ?, "
                "password_changed_at = ?, created_at = ?, "
                "created_by = ?, disabled_at = ?, disabled_by = ?, "
                "disable_reason = ?, password_hash = ? WHERE id = ?"
            ),
            update_params=(*update_values, update_hash, existing),
        )

    imp._each("operators", rows, handle)


def _session_values(row: dict[str, Any]) -> tuple[str, tuple[Any, ...]]:
    _refuse_smuggled(row, ("session_token", "token", "token_hash"), "operator session")
    username = _username(row)
    label = f"session for {username}"
    prefix = _text(row, "token_prefix").strip()
    if _TOKEN_PREFIX.fullmatch(prefix) is None:
        raise ValidationError(
            f"token_prefix must be the identifying prefix like fls_AbCd1234, got {prefix!r}"
        )
    status = require_choice(
        _text(row, "status", default="active"), SESSION_STATUSES, field="status"
    )
    created = _required_timestamp(row, "created_at")
    expires = _required_timestamp(row, "expires_at")
    last_seen = _required_timestamp(row, "last_seen_at")
    revoked_at = _opt_timestamp(row, "revoked_at")
    revoked_by = _free(row, "revoked_by", max_length=80)
    revoke_reason = _free(row, "revoke_reason", max_length=500)
    if expires <= created or parse_ts(expires) - parse_ts(created) > timedelta(
        hours=MAX_SESSION_HOURS
    ):
        raise ValidationError(f"{label} expires at {expires}, outside its issued lifetime")
    if last_seen < created or last_seen >= expires:
        raise ValidationError(f"{label} was last seen at {last_seen}, outside its lifetime")
    if status == "revoked" and not revoked_at:
        raise ValidationError(f"{label} is revoked but has no revoked_at")
    if status == "active" and (revoked_at or revoked_by or revoke_reason):
        raise ValidationError(f"{label} is active but carries revocation stamps")
    if revoked_at and revoked_at < created:
        raise ValidationError(f"{label} was revoked at {revoked_at} before its creation")
    if revoked_at and last_seen > revoked_at:
        raise ValidationError(f"{label} was seen at {last_seen}, after its revocation")
    values = (
        prefix,
        status,
        created,
        expires,
        last_seen,
        revoked_at,
        revoked_by,
        revoke_reason,
    )
    return username, values


def import_operator_sessions(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        username, values = _session_values(row)
        operator = _operator(imp, username)
        if str(values[2]) < str(operator["created_at"]):
            raise ValidationError(f"session for {username} was created before the operator existed")
        candidates = imp.conn.execute(
            "SELECT * FROM operator_sessions WHERE operator_id = ? "
            "AND token_prefix = ? AND created_at = ? ORDER BY id",
            (int(operator["id"]), values[0], values[2]),
        ).fetchall()
        existing_row = _pick_candidate(candidates, _SESSION_FIELDS, values)
        existing = int(existing_row["id"]) if existing_row is not None else None
        marker = _marker(f"session|{username}|{values[0]}|{values[2]}")
        restored = values
        if values[1] == "active":
            restored = (
                values[0],
                "revoked",
                *values[2:5],
                max(str(values[2]), str(values[4])),
                RESTORED_BY,
                "session not restored; sign in again",
            )
        if existing_row is not None and not str(existing_row["token_hash"]).startswith(
            RESTORED_HASH_PREFIX
        ):
            update_values, update_hash = values, str(existing_row["token_hash"])
        else:
            update_values, update_hash = restored, marker
        imp.upsert(
            "operator_sessions",
            f"{username}/{values[0]}",
            existing,
            insert_sql=(
                "INSERT INTO operator_sessions (operator_id, "
                "token_prefix, status, created_at, expires_at, "
                "last_seen_at, revoked_at, revoked_by, revoke_reason, "
                "token_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(operator["id"]), *restored, marker),
            update_sql=(
                "UPDATE operator_sessions SET token_prefix = ?, "
                "status = ?, created_at = ?, expires_at = ?, "
                "last_seen_at = ?, revoked_at = ?, revoked_by = ?, "
                "revoke_reason = ?, token_hash = ? WHERE id = ?"
            ),
            update_params=(*update_values, update_hash, existing),
        )

    imp._each("operator_sessions", rows, handle)


def _ledger(
    imp: _Importer,
    entity: str,
    rows: list[Any],
    existing_rows: list[tuple[Any, ...]],
    handle: Any,
) -> None:
    """Consume identical ledger rows one-for-one; insert the rest."""
    existing: dict[tuple[Any, ...], int] = {}
    for values in existing_rows:
        existing[values] = existing.get(values, 0) + 1

    def apply(row: dict[str, Any]) -> None:
        values, key, insert = handle(row)
        if existing.get(values, 0):
            existing[values] -= 1
            if imp.conflict(entity, key) == "update":
                imp.counts[entity]["updated"] += 1
            return
        insert()
        imp.counts[entity]["created"] += 1

    imp._each(entity, rows, apply)


def import_login_attempts(imp: _Importer, rows: list[Any]) -> None:
    existing_rows = [
        tuple(row)
        for row in imp.conn.execute(
            "SELECT COALESCE(o.username, ''), l.username, l.outcome, "
            "l.reason, l.attempted_at FROM login_attempts l "
            "LEFT JOIN operators o ON o.id = l.operator_id"
        )
    ]

    def handle(row: dict[str, Any]) -> tuple[Any, ...]:
        username = _username(row)
        operator_username = (
            _username(row, "operator_username") if _text(row, "operator_username") else ""
        )
        outcome = require_choice(_text(row, "outcome"), ("success", "denied"), field="outcome")
        reason = _text(row, "reason").strip()
        attempted = _required_timestamp(row, "attempted_at")
        label = f"login attempt for {username}"
        if outcome == "success" and reason:
            raise ValidationError(f"{label} succeeded but carries reason {reason!r}")
        if outcome == "denied" and reason not in _LOGIN_REASONS:
            raise ValidationError(f"{label} was denied with unknown reason {reason!r}")
        if reason == "unknown_user" and operator_username:
            raise ValidationError(f"{label} names an operator but was an unknown user")
        if reason != "unknown_user" and operator_username != username:
            raise ValidationError(f"{label} does not name the operator it judged")
        operator_id = None
        if operator_username:
            operator = _operator(imp, operator_username)
            operator_id = int(operator["id"])
            if attempted < str(operator["created_at"]):
                raise ValidationError(f"{label} predates the operator's creation")
        values = (operator_username, username, outcome, reason, attempted)

        def insert() -> None:
            imp.conn.execute(
                "INSERT INTO login_attempts (operator_id, username, "
                "outcome, reason, attempted_at) VALUES (?, ?, ?, ?, ?)",
                (operator_id, username, outcome, reason, attempted),
            )

        return values, f"{username}@{attempted}", insert

    _ledger(imp, "login_attempts", rows, existing_rows, handle)
