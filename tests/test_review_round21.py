"""Adversarial review round 21: operator sessions and feature flags."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import flags, sessions
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.flags_schema import apply_flags_schema
from frostline.sessions_schema import apply_sessions_schema
from frostline.timeutil import format_ts, now_ts, parse_ts

PASSWORD = "correct horse battery"
TOKEN_LOOKALIKE = "fls_abcdefgh12345678"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sessions_schema(conn)
    yield conn


@pytest.fixture()
def fconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_flags_schema(conn)
    conn.execute(
        "INSERT INTO sites (code, name, created_at) VALUES ('NORTH', 'North', ?)",
        (now_ts(),),
    )
    conn.execute(
        "INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme', ?)",
        (now_ts(),),
    )
    conn.commit()
    yield conn


def make(conn: sqlite3.Connection, username: str = "sam.reed", **kwargs: object) -> dict:
    return sessions.create_operator(conn, username, PASSWORD, **kwargs)  # type: ignore[arg-type]


def test_change_password_guesses_feed_lockout(sconn: sqlite3.Connection) -> None:
    make(sconn)
    for _ in range(sessions.MAX_FAILED_ATTEMPTS):
        with pytest.raises(StateError, match=r"does not match|locked"):
            sessions.change_password(sconn, "sam.reed", "wrong password!", "brand new password")
    operator = sessions.get_operator(sconn, "sam.reed")
    assert operator["failed_attempts"] == sessions.MAX_FAILED_ATTEMPTS
    assert operator["locked"] is True
    # The lock binds every password-proof path, not just login: even
    # the correct current password cannot rotate while locked.
    with pytest.raises(StateError, match="locked"):
        sessions.change_password(sconn, "sam.reed", PASSWORD, "brand new password")
    assert sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["reason"] == "locked"


def test_login_cannot_predate_account_or_password_change(
    sconn: sqlite3.Connection,
) -> None:
    created = make(sconn)
    before = format_ts(parse_ts(str(created["created_at"])) - timedelta(hours=1))
    with pytest.raises(ValidationError, match="before"):
        sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8, at=before)
    sessions.change_password(sconn, "sam.reed", PASSWORD, "brand new password")
    with pytest.raises(ValidationError, match="before"):
        sessions.login(sconn, "sam.reed", "brand new password", valid_hours=8, at=before)
    assert sconn.execute("SELECT COUNT(*) AS n FROM operator_sessions").fetchone()["n"] == 0


def test_logout_cannot_predate_session(sconn: sqlite3.Connection) -> None:
    make(sconn)
    result = sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)
    before = format_ts(parse_ts(now_ts()) - timedelta(hours=1))
    with pytest.raises(ValidationError, match="before"):
        sessions.logout(sconn, str(result["session_token"]), at=before)
    assert sessions.verify_session(sconn, str(result["session_token"]))["ok"] is True


def test_huge_session_id_is_typed(sconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="session id"):
        sessions.revoke_session(sconn, 10**30)


def test_unicode_folding_does_not_canonicalise_names(
    sconn: sqlite3.Connection, fconn: sqlite3.Connection
) -> None:
    # U+212A KELVIN SIGN lowercases to ASCII "k"; it must not become
    # the same account or flag as the ASCII spelling.
    with pytest.raises(ValidationError, match="username must be"):
        sessions.create_operator(sconn, "\u212aevin.reed", PASSWORD)
    with pytest.raises(ValidationError, match="flag key must"):
        flags.create_flag(fconn, "\u212aey-flow")


def test_surrogate_inputs_are_typed(sconn: sqlite3.Connection, fconn: sqlite3.Connection) -> None:
    bad = "\ud800" * 12
    with pytest.raises(ValidationError):
        sessions.create_operator(sconn, "sam.reed", bad)
    make(sconn)
    with pytest.raises(ValidationError):
        sessions.login(sconn, "sam.reed", bad, valid_hours=8)
    with pytest.raises(ValidationError):
        sessions.verify_session(sconn, bad)
    with pytest.raises(ValidationError):
        flags.bucket_for("new-flow", bad)
    flags.create_flag(fconn, "new-flow", enabled=True, rollout_percent=50)
    with pytest.raises(ValidationError):
        flags.evaluate(fconn, "new-flow", subject=bad)


def test_token_lookalike_actor_is_not_stored(
    sconn: sqlite3.Connection, fconn: sqlite3.Connection
) -> None:
    make(sconn, actor=TOKEN_LOOKALIKE)
    sessions.disable_operator(sconn, "sam.reed", actor=TOKEN_LOOKALIKE)
    flags.create_flag(
        fconn, "new-flow", description=f"see {TOKEN_LOOKALIKE}", actor=TOKEN_LOOKALIKE
    )
    stored = " ".join(
        str(value)
        for table in ("operators", "feature_flags", "feature_flag_history", "audit_log")
        for row in sconn.execute(f"SELECT * FROM {table}")
        for value in dict(row).values()
    )
    assert TOKEN_LOOKALIKE not in stored


def test_last_active_admin_cannot_be_disabled_or_demoted(
    sconn: sqlite3.Connection,
) -> None:
    make(sconn, "amy.admin", role="admin")
    make(sconn, "sam.reed", role="operator")
    with pytest.raises(StateError, match="last active admin"):
        sessions.disable_operator(sconn, "amy.admin", actor="ops")
    with pytest.raises(StateError, match="last active admin"):
        sessions.set_role(sconn, "amy.admin", "viewer", actor="ops")
    make(sconn, "bea.admin", role="admin")
    assert sessions.set_role(sconn, "amy.admin", "viewer", actor="ops")["role"] == "viewer"
    with pytest.raises(StateError, match="last active admin"):
        sessions.disable_operator(sconn, "bea.admin", actor="ops")


def test_corrupt_session_row_fails_closed(sconn: sqlite3.Connection) -> None:
    make(sconn, role="viewer")
    token = str(sessions.login(sconn, "sam.reed", PASSWORD, valid_hours=8)["session_token"])
    sconn.execute("PRAGMA ignore_check_constraints = ON")
    sconn.execute("UPDATE operator_sessions SET status = 'pending'")
    sconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        sessions.verify_session(sconn, token)
    sconn.execute("UPDATE operator_sessions SET status = 'active'")
    sconn.execute("UPDATE operators SET role = 'superuser'")
    sconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        sessions.verify_session(sconn, token, required_role="admin")


def test_corrupt_flag_row_fails_closed(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow", enabled=True, rollout_percent=50)
    fconn.execute("PRAGMA ignore_check_constraints = ON")
    fconn.execute("UPDATE feature_flags SET rollout_percent = 101")
    fconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        flags.evaluate(fconn, "new-flow", subject="worker-1")
    fconn.execute("UPDATE feature_flags SET rollout_percent = 50, enabled = 2")
    fconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        flags.evaluate(fconn, "new-flow", subject="worker-1")
    fconn.execute("UPDATE feature_flags SET enabled = 1")
    fconn.execute(
        "INSERT INTO feature_flag_overrides (flag_id, subject_type, subject_code, "
        "enabled, created_at) VALUES (1, 'customer', 'ACME', 2, ?)",
        (now_ts(),),
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        flags.evaluate(fconn, "new-flow", customer_code="ACME")


def test_corrupt_flag_history_detail_is_typed(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow")
    fconn.execute("UPDATE feature_flag_history SET detail = 'not json'")
    fconn.commit()
    with pytest.raises(DatabaseError, match="corrupt"):
        flags.flag_history(fconn, "new-flow")


def test_bucket_subject_must_be_bounded_text(fconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="subject"):
        flags.bucket_for("new-flow", 12345)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="subject"):
        flags.bucket_for("new-flow", "x" * 257)
    flags.create_flag(fconn, "new-flow", enabled=True, rollout_percent=50)
    with pytest.raises(ValidationError, match="subject"):
        flags.evaluate(fconn, "new-flow", subject="x" * 257)
