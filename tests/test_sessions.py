"""Service tests for operator accounts, login, and sessions."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import sessions
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.sessions_schema import apply_sessions_schema
from frostline.timeutil import format_ts, now_ts, parse_ts

PASSWORD = "correct horse battery"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sessions_schema(conn)
    yield conn


def make(conn: sqlite3.Connection, username: str = "sam.reed", **kwargs: object) -> dict:
    defaults: dict[str, object] = {"actor": "ops"}
    defaults.update(kwargs)
    return sessions.create_operator(conn, username, PASSWORD, **defaults)  # type: ignore[arg-type]


def at(minutes: int) -> str:
    return format_ts(parse_ts(now_ts()) + timedelta(minutes=minutes))


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("login_attempts", "operator_sessions", "operators"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="operator session tables are missing"):
        sessions.create_operator(conn, "sam.reed", PASSWORD)
    apply_sessions_schema(conn)
    apply_sessions_schema(conn)  # second apply is a no-op
    assert make(conn)["status"] == "active"
    with pytest.raises(DatabaseError, match="partially present"):
        conn.execute("DROP TABLE login_attempts")
        apply_sessions_schema(conn)


def test_create_stores_only_pbkdf2_hash(sconn: sqlite3.Connection) -> None:
    created = make(sconn, role="admin", display_name="Sam Reed")
    assert created["username"] == "sam.reed"
    assert created["role"] == "admin"
    assert created["locked"] is False
    assert "password_hash" not in created
    row = sconn.execute("SELECT * FROM operators").fetchone()
    assert row["password_hash"].startswith("pbkdf2_sha256$600000$")
    assert PASSWORD not in str(dict(row))
    fetched = sessions.get_operator(sconn, "SAM.REED")
    assert fetched["display_name"] == "Sam Reed"
    audit = sconn.execute("SELECT action FROM audit_log WHERE entity = 'operator'").fetchall()
    assert [entry["action"] for entry in audit] == ["operator.created"]


def test_create_validation_and_recycling(sconn: sqlite3.Connection) -> None:
    for bad in ("ab", "has space", "-lead", "UPPER OK!", "", "x" * 65):
        with pytest.raises(ValidationError, match="username must be"):
            sessions.create_operator(sconn, bad, PASSWORD)
    with pytest.raises(ValidationError, match="at least 10"):
        sessions.create_operator(sconn, "sam.reed", "short")
    with pytest.raises(ValidationError, match="role must be one of"):
        make(sconn, role="superuser")
    make(sconn)
    with pytest.raises(ConflictError, match="never recycled"):
        make(sconn, "Sam.Reed")
    sessions.disable_operator(sconn, "sam.reed", actor="ops")
    with pytest.raises(ConflictError, match="never recycled"):
        make(sconn)


def test_login_success_issues_hashed_session(sconn: sqlite3.Connection) -> None:
    make(sconn, role="operator")
    result = sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)
    assert result["ok"] is True
    token = str(result["session_token"])
    assert token.startswith("fls_")
    row = sconn.execute("SELECT * FROM operator_sessions").fetchone()
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in str(dict(row))
    assert row["token_prefix"] == token[:12]
    verified = sessions.verify_session(sconn, token, required_role="viewer")
    assert verified["ok"] is True
    assert verified["username"] == "sam.reed"
    assert sessions.verify_session(sconn, token, required_role="admin")["reason"] == (
        "role_not_granted"
    )
    history = sessions.login_history(sconn, username="sam.reed")
    assert [(entry["outcome"], entry["reason"]) for entry in history] == [("success", "")]
    assert sessions.get_operator(sconn, "sam.reed")["last_login_at"] != ""


def test_login_denials_and_unknown_user_audit(sconn: sqlite3.Connection) -> None:
    make(sconn)
    assert sessions.login(sconn, "nobody.here", PASSWORD, valid_hours=8)["reason"] == (
        "unknown_user"
    )
    assert sessions.login(sconn, "sam.reed", "wrong password!", valid_hours=8)["reason"] == (
        "bad_password"
    )
    history = sessions.login_history(sconn)
    assert [(entry["username"], entry["reason"]) for entry in history] == [
        ("sam.reed", "bad_password"),
        ("nobody.here", "unknown_user"),
    ]
    assert history[1]["operator_id"] is None
    assert sessions.get_operator(sconn, "sam.reed")["failed_attempts"] == 1
    with pytest.raises(ValidationError, match="password must be text"):
        sessions.login(sconn, "sam.reed", 12345, valid_hours=8)  # type: ignore[arg-type]


def test_lockout_after_five_failures_and_expiry(sconn: sqlite3.Connection) -> None:
    make(sconn)
    for _ in range(sessions.MAX_FAILED_ATTEMPTS - 1):
        assert (
            sessions.login(sconn, "sam.reed", "wrong password!", valid_hours=8)["locked_until"]
            == ""
        )
    fifth = sessions.login(sconn, "sam.reed", "wrong password!", valid_hours=8)
    assert fifth["reason"] == "bad_password"
    assert fifth["locked_until"] != ""
    # Even the right password is refused while locked, and the
    # attempt neither extends the lock nor feeds the counter.
    locked = sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)
    assert locked["reason"] == "locked"
    assert locked["locked_until"] == fifth["locked_until"]
    assert sessions.get_operator(sconn, "sam.reed")["failed_attempts"] == 5
    actions = [
        entry["action"]
        for entry in sconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'operator' ORDER BY id"
        )
    ]
    assert actions == ["operator.created", "operator.locked"]
    # After the lock lifts the count starts over and login works.
    after = at(sessions.LOCKOUT_MINUTES + 1)
    assert sessions.login(sconn, "sam.reed", "wrong password!", valid_hours=8, at=after)[
        "reason"
    ] == ("bad_password")
    assert sessions.get_operator(sconn, "sam.reed")["failed_attempts"] == 1
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8, at=after)["ok"] is True
    assert sessions.get_operator(sconn, "sam.reed")["failed_attempts"] == 0


def test_admin_unlock_clears_lockout(sconn: sqlite3.Connection) -> None:
    make(sconn)
    for _ in range(sessions.MAX_FAILED_ATTEMPTS):
        sessions.login(sconn, "sam.reed", "wrong password!", valid_hours=8)
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["reason"] == "locked"
    unlocked = sessions.unlock_operator(sconn, "sam.reed", actor="ops")
    assert unlocked["locked"] is False
    assert unlocked["failed_attempts"] == 0
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["ok"] is True


def test_disabled_operator_cannot_login_and_sessions_die(
    sconn: sqlite3.Connection,
) -> None:
    make(sconn)
    token = str(sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["session_token"])
    disabled = sessions.disable_operator(sconn, "sam.reed", reason="left", actor="ops")
    assert disabled["status"] == "disabled"
    assert sessions.verify_session(sconn, token)["reason"] == "revoked"
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["reason"] == "disabled"
    sessions.enable_operator(sconn, "sam.reed", actor="ops")
    assert sessions.verify_session(sconn, token)["reason"] == "revoked"  # stays dead
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["ok"] is True


def test_session_expiry_logout_and_revoke(sconn: sqlite3.Connection) -> None:
    make(sconn)
    first = sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=1)
    token = str(first["session_token"])
    assert sessions.verify_session(sconn, token, at=at(59))["ok"] is True
    assert sessions.verify_session(sconn, token, at=at(61))["reason"] == "expired"
    assert sessions.verify_session(sconn, "fls_nope")["reason"] == "unknown_session"
    assert sessions.logout(sconn, "fls_nope")["ok"] is False
    assert sessions.logout(sconn, token)["ok"] is True
    assert sessions.logout(sconn, token)["ok"] is True  # idempotent
    assert sessions.verify_session(sconn, token)["reason"] == "revoked"
    second = sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)
    revoked = sessions.revoke_session(
        sconn, int(second["session_id"]), reason="lost laptop", actor="ops"
    )
    assert revoked["status"] == "revoked"
    assert sessions.revoke_session(sconn, int(second["session_id"]))["status"] == "revoked"
    with pytest.raises(NotFoundError):
        sessions.revoke_session(sconn, 9999)
    listed = sessions.list_sessions(sconn, username="sam.reed", status="revoked")
    assert len(listed) == 2
    assert all("token_hash" not in entry for entry in listed)


def test_role_change_judged_live(sconn: sqlite3.Connection) -> None:
    make(sconn, role="viewer")
    token = str(sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["session_token"])
    assert sessions.verify_session(sconn, token, required_role="operator")["reason"] == (
        "role_not_granted"
    )
    sessions.set_role(sconn, "sam.reed", "admin", actor="ops")
    verified = sessions.verify_session(sconn, token, required_role="admin")
    assert verified["ok"] is True
    assert verified["role"] == "admin"


def test_change_and_reset_password_revoke_sessions(sconn: sqlite3.Connection) -> None:
    make(sconn)
    token = str(sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["session_token"])
    with pytest.raises(StateError, match="does not match"):
        sessions.change_password(sconn, "sam.reed", "wrong password!", "brand new password")
    with pytest.raises(ValidationError, match="must differ"):
        sessions.change_password(sconn, "sam.reed", PASSWORD, PASSWORD)
    changed = sessions.change_password(sconn, "sam.reed", PASSWORD, "brand new password")
    assert changed["sessions_revoked"] == 1
    assert sessions.verify_session(sconn, token)["reason"] == "revoked"
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["reason"] == ("bad_password")
    assert sessions.login(sconn, "sam.reed", "brand new password", valid_hours=8)["ok"] is True
    reset = sessions.reset_password(sconn, "sam.reed", "reset by admin!", actor="ops")
    assert reset["sessions_revoked"] == 1
    assert sessions.login(sconn, "sam.reed", "reset by admin!", valid_hours=8)["ok"] is True


def test_list_operators_filters(sconn: sqlite3.Connection) -> None:
    make(sconn, "amy.admin", role="admin")
    make(sconn, "sam.reed", role="operator")
    make(sconn, "vic.viewer", role="viewer")
    sessions.disable_operator(sconn, "vic.viewer", actor="ops")
    assert [op["username"] for op in sessions.list_operators(sconn)] == [
        "amy.admin",
        "sam.reed",
        "vic.viewer",
    ]
    assert [op["username"] for op in sessions.list_operators(sconn, role="admin")] == ["amy.admin"]
    assert [op["username"] for op in sessions.list_operators(sconn, status="disabled")] == [
        "vic.viewer"
    ]
    with pytest.raises(NotFoundError):
        sessions.get_operator(sconn, "nobody.here")
