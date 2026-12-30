"""Deep boundary tests for operator sessions and feature flags.

Lockout at the exact second, expiry/revocation precedence, the role
matrix, rollout thresholds, override precedence, seeded invariants.
"""

from __future__ import annotations

import hashlib
import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import flags, sessions
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.flags_schema import apply_flags_schema
from frostline.sessions_schema import apply_sessions_schema
from frostline.timeutil import format_ts, now_ts, parse_ts

PASSWORD = "correct horse battery"
WRONG = "wrong password!"


def shift(ts: str, **kwargs: float) -> str:
    return format_ts(parse_ts(ts) + timedelta(**kwargs))


T0 = shift(now_ts(), days=1)  # tomorrow: logins never predate creation


@pytest.fixture()
def conn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sessions_schema(conn)
    apply_flags_schema(conn)
    for table, codes in (("sites", ("NORTH", "SOUTH")), ("customers", ("ACME", "GLOBEX"))):
        sql = f"INSERT INTO {table} (code, name, created_at) VALUES (?, ?, ?)"
        conn.executemany(sql, [(code, code, T0) for code in codes])
    conn.commit()
    yield conn


def make(conn: sqlite3.Connection, username: str = "sam.reed", **kwargs: object) -> dict:
    return sessions.create_operator(conn, username, PASSWORD, actor="ops", **kwargs)  # type: ignore[arg-type]


def login_ok(conn: sqlite3.Connection, username: str = "sam.reed", **kwargs: object) -> dict:
    # The operator states the session lifetime; tests state 8 hours
    # unless a case names its own span.
    kwargs.setdefault("valid_hours", 8)
    result = sessions.login(conn, username, PASSWORD, **kwargs)  # type: ignore[arg-type]
    assert result["ok"] is True, result
    return result


def audit_actions(conn: sqlite3.Connection, entity: str) -> list[str]:
    sql = "SELECT action FROM audit_log WHERE entity = ? ORDER BY id"
    return [str(row["action"]) for row in conn.execute(sql, (entity,))]


BAD_USERNAMES = (
    "ab",
    "x" * 65,
    "_lead",
    ".lead",
    "-lead",
    "has space",
    "sam@reed",
    "säm.reed",
    "sam/reed",
    "sam#reed",
    "éclair",
    "",
    "  ",
)


@pytest.mark.parametrize("username", BAD_USERNAMES)
def test_username_refused_shapes(conn: sqlite3.Connection, username: str) -> None:
    with pytest.raises(ValidationError, match="username must be"):
        sessions.create_operator(conn, username, PASSWORD)
    assert sessions.list_operators(conn) == []


def test_username_exact_bounds_and_canonicalisation(conn: sqlite3.Connection) -> None:
    assert make(conn, "abc")["username"] == "abc"  # exactly 3
    assert make(conn, "a" * 64)["username"] == "a" * 64  # exactly 64
    assert make(conn, "  Sam.Reed  ")["username"] == "sam.reed"  # trimmed, lowered
    assert make(conn, "9lives")["username"] == "9lives"  # digit start is fine
    with pytest.raises(ValidationError, match="username must be text"):
        sessions.create_operator(conn, 42, PASSWORD)  # type: ignore[arg-type]


def test_password_exact_bounds(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="at least 10"):
        sessions.create_operator(conn, "sam.reed", "x" * 9)
    with pytest.raises(ValidationError, match="at most 256"):
        sessions.create_operator(conn, "sam.reed", "x" * 257)
    sessions.create_operator(conn, "sam.reed", "x" * 10)  # exactly 10
    sessions.create_operator(conn, "amy.admin", "y" * 256)  # exactly 256
    assert sessions.login(conn, "amy.admin", "y" * 256, valid_hours=8)["ok"] is True
    # Over-long is a validation error (no count); empty counts.
    with pytest.raises(ValidationError, match="password must be text"):
        sessions.login(conn, "sam.reed", "x" * 257, valid_hours=8)
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 0
    assert sessions.login(conn, "sam.reed", "", valid_hours=8)["reason"] == "bad_password"
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 1


def test_display_name_and_actor_scrub_token_lookalikes(conn: sqlite3.Connection) -> None:
    fake = "fls_" + "A" * 40
    created = sessions.create_operator(
        conn, "sam.reed", PASSWORD, display_name=f"Sam {fake}", actor=fake
    )
    assert fake not in str(created)
    assert (created["display_name"], created["created_by"]) == ("Sam fls_***", "fls_***")
    token = str(login_ok(conn)["session_token"])
    disabled = sessions.disable_operator(conn, "sam.reed", reason=token, actor=token)
    assert token not in str(disabled)
    assert (disabled["disabled_by"], disabled["disable_reason"]) == ("fls_***", "fls_***")
    actors = [str(row["actor"]) for row in conn.execute("SELECT actor FROM audit_log")]
    assert all(fake not in actor and token not in actor for actor in actors)
    with pytest.raises(ValidationError, match="display_name must be at most 120"):
        sessions.create_operator(conn, "amy.admin", PASSWORD, display_name="x" * 121)


def test_lockout_interleave_exact_boundary_and_second_cycle(conn: sqlite3.Connection) -> None:
    make(conn)
    for _ in range(4):
        sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)
    login_ok(conn, at=T0)  # success resets the count
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 0
    for _ in range(4):
        assert sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)["locked_until"] == ""
    locked_until = str(
        sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)["locked_until"]
    )
    assert locked_until == shift(T0, minutes=sessions.LOCKOUT_MINUTES)
    # One second early: refused, lock neither extended nor fed.
    early = sessions.login(
        conn, "sam.reed", PASSWORD, valid_hours=8, at=shift(locked_until, seconds=-1)
    )
    assert early["reason"] == "locked" and early["locked_until"] == locked_until
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 5
    assert (
        sessions.login(conn, "sam.reed", PASSWORD, valid_hours=8, at=locked_until)["ok"] is True
    )  # exact lift
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 0
    for _ in range(5):  # a second cycle locks again from a clean count
        again = sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=locked_until)
    assert again["locked_until"] == shift(locked_until, minutes=sessions.LOCKOUT_MINUTES)
    assert audit_actions(conn, "operator").count("operator.locked") == 2


def test_disabled_beats_locked_and_never_counts(conn: sqlite3.Connection) -> None:
    make(conn)
    for _ in range(5):
        sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)
    sessions.disable_operator(conn, "sam.reed", actor="ops")
    # Disabled is judged before locked and before the password.
    assert sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)["reason"] == "disabled"
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 5
    enabled = sessions.enable_operator(conn, "sam.reed", actor="ops")
    assert enabled["failed_attempts"] == 0 and enabled["locked_until"] == ""
    assert sessions.login(conn, "sam.reed", PASSWORD, valid_hours=8, at=T0)["ok"] is True


def test_unlock_and_lifecycle_idempotence(conn: sqlite3.Connection) -> None:
    make(conn)
    sessions.unlock_operator(conn, "sam.reed", actor="ops")  # nothing to clear
    assert "operator.unlocked" not in audit_actions(conn, "operator")
    sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)
    sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)
    assert sessions.unlock_operator(conn, "sam.reed", actor="ops")["failed_attempts"] == 0
    assert audit_actions(conn, "operator").count("operator.unlocked") == 1
    first = sessions.disable_operator(conn, "sam.reed", reason="left", actor="ops")
    second = sessions.disable_operator(conn, "sam.reed", reason="other", actor="amy")
    assert second["disable_reason"] == first["disable_reason"] == "left"  # first stands
    assert audit_actions(conn, "operator").count("operator.disabled") == 1
    sessions.enable_operator(conn, "sam.reed", actor="ops")
    sessions.enable_operator(conn, "sam.reed", actor="ops")  # idempotent
    assert audit_actions(conn, "operator").count("operator.enabled") == 1
    with pytest.raises(NotFoundError):
        sessions.unlock_operator(conn, "nobody.here")
    # Unknown names are canonicalised in the audit; malformed refused.
    assert (
        sessions.login(conn, "  Nobody.Here ", PASSWORD, valid_hours=8, at=T0)["username"]
        == "nobody.here"
    )
    with pytest.raises(ValidationError, match="username must be"):
        sessions.login(conn, "not a name!", PASSWORD, valid_hours=8, at=T0)


def test_seeded_lockout_counter_model(conn: sqlite3.Connection) -> None:
    make(conn)
    rng = random.Random(20261226)
    failures, locked_until, moment = 0, "", T0
    for _ in range(24):
        moment = shift(moment, minutes=rng.choice([0, 1, 7, 16]))
        good = rng.random() < 0.4
        result = sessions.login(
            conn, "sam.reed", PASSWORD if good else WRONG, valid_hours=8, at=moment
        )
        if locked_until and locked_until <= moment:
            failures, locked_until = 0, ""
        if locked_until:
            assert result["reason"] == "locked", result
        elif good:
            assert result["ok"] is True, result
            failures = 0
        else:
            assert result["reason"] == "bad_password", result
            failures += 1
            if failures >= sessions.MAX_FAILED_ATTEMPTS:
                locked_until = shift(moment, minutes=sessions.LOCKOUT_MINUTES)
        assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == failures


def test_session_expiry_exact_second_and_span(conn: sqlite3.Connection) -> None:
    make(conn)
    for hours in (0, -1, 721, True, 1.5, "12"):
        with pytest.raises(ValidationError, match="valid_hours"):
            sessions.login(conn, "sam.reed", PASSWORD, valid_hours=hours)  # type: ignore[arg-type]
    assert sessions.list_sessions(conn) == []
    token = str(login_ok(conn, at=T0, valid_hours=1)["session_token"])
    assert sessions.verify_session(conn, token, at=T0)["ok"] is True  # creation moment
    assert sessions.verify_session(conn, token, at=shift(T0, seconds=-1))["reason"] == (
        "not_yet_valid"
    )
    assert sessions.verify_session(conn, token, at=shift(T0, hours=1, seconds=-1))["ok"]
    assert sessions.verify_session(conn, token, at=shift(T0, hours=1))["reason"] == "expired"
    assert login_ok(conn, at=T0, valid_hours=720)["expires_at"] == shift(T0, hours=720)
    # Offset presentations are judged as the UTC moment they name.
    offset = login_ok(conn, at="2027-06-01T02:00:00+02:00", valid_hours=1)
    assert offset["expires_at"] == "2027-06-01T01:00:00Z"
    with pytest.raises(ValidationError, match="timezone"):
        sessions.login(conn, "sam.reed", PASSWORD, valid_hours=8, at="2027-06-01T00:00:00")
    login_ok(conn, at=shift(T0, hours=2))  # backdated success never rewinds
    login_ok(conn, at=shift(T0, hours=1))
    assert sessions.get_operator(conn, "sam.reed")["last_login_at"] == "2027-06-01T00:00:00Z"


def test_verify_denial_precedence(conn: sqlite3.Connection) -> None:
    make(conn, role="viewer")
    token = str(login_ok(conn, at=T0, valid_hours=1)["session_token"])
    late = sessions.verify_session(conn, token, at=shift(T0, hours=2), required_role="admin")
    assert late["reason"] == "expired"  # expired beats under-roled
    sessions.logout(conn, token, at=T0)
    assert sessions.verify_session(conn, token, at=shift(T0, hours=2))["reason"] == "revoked"
    assert sessions.verify_session(conn, token, at=shift(T0, seconds=-1))["reason"] == (
        "not_yet_valid"  # not-yet-valid beats revoked
    )
    # Directly disabled (sessions live): after expiry, before role.
    second = str(login_ok(conn, at=T0, valid_hours=1)["session_token"])
    conn.execute(
        "UPDATE operators SET status = 'disabled', disabled_at = ? WHERE username = 'sam.reed'",
        (T0,),
    )
    conn.commit()
    assert sessions.verify_session(conn, second, at=T0, required_role="admin")["reason"] == (
        "operator_disabled"
    )
    assert sessions.verify_session(conn, second, at=shift(T0, hours=2))["reason"] == "expired"
    # Logging out an already-expired session still revokes it, once.
    assert sessions.logout(conn, second, at=shift(T0, hours=3))["ok"] is True
    assert sessions.logout(conn, second, at=shift(T0, hours=3))["ok"] is True
    assert audit_actions(conn, "operator_session") == ["operator.logout"] * 2
    assert sessions.logout(conn, "fls_unknown") == {"ok": False, "reason": "unknown_session"}


def test_role_matrix_and_live_downgrade(conn: sqlite3.Connection) -> None:
    rank = {"viewer": 1, "operator": 2, "admin": 3}
    tokens = {}
    for role in rank:
        make(conn, f"{role}.user", role=role)
        tokens[role] = str(login_ok(conn, f"{role}.user", at=T0)["session_token"])
    for held, held_rank in rank.items():
        for required, required_rank in rank.items():
            result = sessions.verify_session(
                conn, tokens[held], at=T0, required_role=f" {required.upper()} "
            )
            assert result["ok"] is (held_rank >= required_rank), (held, required)
            if not result["ok"]:
                assert result["reason"] == "role_not_granted"
    with pytest.raises(ValidationError, match="required_role must be one of"):
        sessions.verify_session(conn, tokens["admin"], required_role="superuser")
    sessions.set_role(conn, "operator.user", "viewer", actor="ops")  # judged live
    downgraded = sessions.verify_session(conn, tokens["operator"], at=T0, required_role="operator")
    assert downgraded["reason"] == "role_not_granted"
    sessions.set_role(conn, "operator.user", "viewer", actor="ops")  # same role: no audit
    assert audit_actions(conn, "operator").count("operator.role_changed") == 1


def test_token_shapes_and_last_seen_never_rewinds(conn: sqlite3.Connection) -> None:
    make(conn, role="viewer")
    token = str(login_ok(conn, at=T0)["session_token"])
    assert sessions.verify_session(conn, f"  {token}  ", at=T0)["ok"] is True  # trimmed
    flipped = token[:-1] + ("A" if token[-1] != "A" else "B")
    assert sessions.verify_session(conn, flipped, at=T0)["reason"] == "unknown_session"
    assert sessions.verify_session(conn, token[:12], at=T0)["reason"] == "unknown_session"
    for bad in ("", "   ", "x" * 257, None, 42):
        with pytest.raises(ValidationError, match="session token"):
            sessions.verify_session(conn, bad)  # type: ignore[arg-type]
    sessions.verify_session(conn, token, at=shift(T0, minutes=10))
    sessions.verify_session(conn, token, at=shift(T0, minutes=5))  # earlier, still granted
    denied = sessions.verify_session(conn, token, at=shift(T0, minutes=20), required_role="admin")
    assert denied["ok"] is False
    assert sessions.list_sessions(conn, username="sam.reed")[0]["last_seen_at"] == shift(
        T0, minutes=10
    )


def test_revoke_session_bounds_scrub_and_first_reason(conn: sqlite3.Connection) -> None:
    make(conn)
    session_id = int(login_ok(conn, at=T0)["session_id"])
    for bad in (0, -1, True, "1", 10**30):
        with pytest.raises(ValidationError, match="session id"):
            sessions.revoke_session(conn, bad)  # type: ignore[arg-type]
    fake = "fls_" + "B" * 40
    revoked = sessions.revoke_session(conn, session_id, reason=f"lost {fake}", actor=fake)
    assert (revoked["revoke_reason"], revoked["revoked_by"]) == ("lost fls_***", "fls_***")
    again = sessions.revoke_session(conn, session_id, reason="other", actor="ops")
    assert again["revoke_reason"] == "lost fls_***"  # first revocation stands
    assert audit_actions(conn, "operator_session") == ["operator.session_revoked"]
    with pytest.raises(ValidationError, match="reason must be at most 500"):
        sessions.revoke_session(conn, session_id, reason="x" * 501)


def test_password_change_and_reset_edges(conn: sqlite3.Connection) -> None:
    make(conn)
    token = str(login_ok(conn, at=T0)["session_token"])
    for _ in range(3):
        sessions.login(conn, "sam.reed", WRONG, valid_hours=8, at=T0)
    with pytest.raises(StateError, match="does not match"):
        sessions.change_password(conn, "sam.reed", WRONG, "brand new password")
    assert sessions.get_operator(conn, "sam.reed")["failed_attempts"] == 4  # change feeds it
    changed = sessions.change_password(conn, "sam.reed", PASSWORD, "brand new password")
    assert changed["sessions_revoked"] == 1 and changed["failed_attempts"] == 0
    assert sessions.verify_session(conn, token, at=T0)["reason"] == "revoked"
    # Reset on a disabled account leaves it disabled, may reuse.
    sessions.disable_operator(conn, "sam.reed", actor="ops")
    with pytest.raises(StateError, match="is disabled"):
        sessions.change_password(conn, "sam.reed", "brand new password", "another password!")
    reset = sessions.reset_password(conn, "sam.reed", "brand new password", actor="ops")
    assert reset["status"] == "disabled"
    assert (
        sessions.login(conn, "sam.reed", "brand new password", valid_hours=8, at=T0)["reason"]
        == "disabled"
    )
    with pytest.raises(NotFoundError):
        sessions.reset_password(conn, "nobody.here", "brand new password")


def _insert_operator(conn: sqlite3.Connection, username: str, role: str, status: str) -> int:
    cursor = conn.execute(
        "INSERT INTO operators (username, display_name, role, status, password_hash, "
        "password_changed_at, created_at, created_by, disabled_at) "
        "VALUES (?, '', ?, ?, 'x', ?, ?, 'ops', ?)",
        (username, role, status, T0, T0, T0 if status == "disabled" else ""),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def test_operator_session_history_pagination_tiling(conn: sqlite3.Connection) -> None:
    operator_id = _insert_operator(conn, "sam.reed", "operator", "active")
    for name in ("amy.admin", "vic.viewer", "zoe.ops"):
        _insert_operator(conn, name, "viewer", "disabled")
    page1 = sessions.list_operators(conn, limit=2, offset=0)
    page2 = sessions.list_operators(conn, limit=2, offset=2)
    assert [op["username"] for op in page1 + page2] == [
        "amy.admin",
        "sam.reed",
        "vic.viewer",
        "zoe.ops",
    ]
    assert sessions.list_operators(conn, limit=2, offset=4) == []
    assert len(sessions.list_operators(conn, status=" DISABLED ", role="viewer")) == 3
    with pytest.raises(ValidationError, match="limit"):
        sessions.list_operators(conn, limit=0)
    with pytest.raises(ValidationError, match="offset"):
        sessions.list_operators(conn, offset=-1)
    conn.executemany(
        "INSERT INTO operator_sessions (operator_id, token_prefix, token_hash, status, "
        "created_at, expires_at, last_seen_at, revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                operator_id,
                f"fls_fixture{n}"[:12],
                hashlib.sha256(f"fls_fixture{n}".encode()).hexdigest(),
                "revoked" if n % 2 else "active",
                T0,
                shift(T0, hours=1),
                T0,
                T0 if n % 2 else "",
            )
            for n in range(5)
        ],
    )
    conn.executemany(
        "INSERT INTO login_attempts (operator_id, username, outcome, reason, attempted_at) "
        "VALUES (?, 'sam.reed', ?, ?, ?)",
        [
            (operator_id, "success" if n % 2 else "denied", "" if n % 2 else "locked", T0)
            for n in range(5)
        ],
    )
    conn.commit()
    seen: list[int] = []
    for offset in (0, 2, 4):
        seen += [entry["id"] for entry in sessions.list_sessions(conn, limit=2, offset=offset)]
    assert seen == sorted(seen, reverse=True) and len(set(seen)) == 5  # tiles, newest first
    assert len(sessions.list_sessions(conn, status=" REVOKED ")) == 2
    assert sessions.list_sessions(conn, username="nobody.here") == []
    denied = sessions.login_history(conn, outcome=" DENIED ", limit=2, offset=2)
    assert [entry["reason"] for entry in denied] == ["locked"]
    with pytest.raises(ValidationError, match="outcome must be one of"):
        sessions.login_history(conn, outcome="maybe")


def test_flag_key_exact_bounds(conn: sqlite3.Connection) -> None:
    assert flags.create_flag(conn, "a")["key"] == "a"  # exactly 1; 80 below
    assert flags.create_flag(conn, "a" * 80)["key"] == "a" * 80
    assert flags.create_flag(conn, "  New.Flow_v2-x ")["key"] == "new.flow_v2-x"
    for bad in ("a" * 81, "1flag", ".flag", "_flag", "has space", "", 42, None):
        with pytest.raises(ValidationError, match="flag key must"):
            flags.create_flag(conn, bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="description must be at most 500"):
        flags.create_flag(conn, "ok-flag", description="x" * 501)
    assert flags.create_flag(conn, "ok-flag", description="x" * 500)["description"] == "x" * 500


@pytest.mark.parametrize("percent", [-1, 101, True, 1.5, "50"])
def test_rollout_percent_refused_shapes(conn: sqlite3.Connection, percent: object) -> None:
    with pytest.raises(ValidationError, match="rollout_percent"):
        flags.create_flag(conn, "new-flow", rollout_percent=percent)  # type: ignore[arg-type]
    flags.create_flag(conn, "new-flow")
    with pytest.raises(ValidationError, match="rollout_percent"):
        flags.update_flag(conn, "new-flow", rollout_percent=percent)  # type: ignore[arg-type]
    assert flags.get_flag(conn, "new-flow")["rollout_percent"] == 0
    assert flags.update_flag(conn, "new-flow", rollout_percent=None)["changed"] == []  # no-op


def test_rollout_bucket_exact_threshold(conn: sqlite3.Connection) -> None:
    subject = next(
        candidate
        for n in range(500)
        if 1 <= flags.bucket_for("new-flow", candidate := f"subject-{n}") <= 98
    )
    bucket = flags.bucket_for("new-flow", subject)
    flags.create_flag(conn, "new-flow", enabled=True, rollout_percent=bucket)
    at_threshold = flags.evaluate(conn, "new-flow", subject=subject)
    assert at_threshold["enabled"] is False and at_threshold["reason"] == "rollout_out"
    assert at_threshold["bucket"] == bucket  # bucket == percent is out
    flags.update_flag(conn, "new-flow", rollout_percent=bucket + 1)
    inside = flags.evaluate(conn, "new-flow", subject=subject)
    assert (inside["enabled"], inside["reason"]) == (True, "rollout_in")
    assert flags.bucket_for("NEW-FLOW", subject) == bucket  # key canonicalised
    assert flags.evaluate(conn, "New-Flow", subject=subject)["bucket"] == bucket


def test_rollout_zero_hundred_and_master_switch(conn: sqlite3.Connection) -> None:
    flags.create_flag(conn, "new-flow", enabled=True, rollout_percent=0)
    zero = flags.evaluate(conn, "new-flow", subject="worker-1")
    assert (zero["enabled"], zero["reason"]) == (False, "rollout_out")
    assert zero["bucket"] == flags.bucket_for("new-flow", "worker-1")
    flags.update_flag(conn, "new-flow", rollout_percent=100)
    full = flags.evaluate(conn, "new-flow")  # no subject needed at 100
    assert full["enabled"] is True and full["reason"] == "enabled" and full["bucket"] is None
    flags.update_flag(conn, "new-flow", enabled=False)
    off = flags.evaluate(conn, "new-flow", subject="worker-1")
    assert off["enabled"] is False and off["reason"] == "flag_disabled"  # switch beats 100


def test_evaluate_subject_precedence_and_unknown(conn: sqlite3.Connection) -> None:
    flags.create_flag(conn, "new-flow", enabled=True, rollout_percent=50)
    explicit = flags.evaluate(
        conn, "new-flow", subject=" worker-9 ", site_code="NORTH", customer_code="ACME"
    )
    assert explicit["subject"] == "worker-9"  # explicit subject wins, trimmed
    assert explicit["bucket"] == flags.bucket_for("new-flow", "worker-9")
    by_customer = flags.evaluate(
        conn, "new-flow", subject="   ", site_code="north", customer_code="acme"
    )
    assert by_customer["subject"] == "ACME"  # blank subject falls through; codes canonical
    assert flags.evaluate(conn, "new-flow", site_code="south")["subject"] == "SOUTH"
    cased = flags.evaluate(conn, "new-flow", subject="Acme")  # bucketed verbatim, case included
    assert cased["bucket"] == flags.bucket_for("new-flow", "Acme")
    for kwargs in ({"subject": 5}, {"site_code": ""}, {"customer_code": "has space"}):
        with pytest.raises(ValidationError):
            flags.evaluate(conn, "new-flow", **kwargs)  # type: ignore[arg-type]
    assert flags.evaluate(conn, "missing", site_code="NORTH", customer_code="ACME") == {  # off
        "key": "missing",
        "enabled": False,
        "reason": "unknown_flag",
        "bucket": None,
    }
    with pytest.raises(ValidationError, match="site_code"):
        flags.evaluate(conn, "missing", site_code="")
    with pytest.raises(ValidationError, match="flag key must"):
        flags.evaluate(conn, "1bad-key")


def test_override_noop_flip_and_remove_edges(conn: sqlite3.Connection) -> None:
    flags.create_flag(conn, "new-flow")
    set_on = flags.set_override(
        conn, "new-flow", subject_type=" Customer ", subject_code="acme", enabled=True
    )
    assert set_on["subject_type"] == "customer" and set_on["subject_code"] == "ACME"
    flags.set_override(conn, "new-flow", subject_type="customer", subject_code="ACME", enabled=True)
    assert [entry["action"] for entry in flags.flag_history(conn, "new-flow")] == [
        "override_set",
        "created",
    ]  # same-value re-set writes no history
    flags.set_override(
        conn, "new-flow", subject_type="customer", subject_code="ACME", enabled=False
    )
    history = flags.flag_history(conn, "new-flow")
    assert history[0]["action"] == "override_set" and history[0]["detail"]["enabled"] is False
    # Removing for a ghost subject is a no-op; unknown flag is not.
    assert (
        flags.remove_override(conn, "new-flow", subject_type="site", subject_code="GHOST")[
            "removed"
        ]
        is False
    )
    assert len(flags.flag_history(conn, "new-flow")) == 3
    with pytest.raises(NotFoundError, match="feature flag"):
        flags.remove_override(conn, "missing", subject_type="site", subject_code="NORTH")
    with pytest.raises(ValidationError, match="enabled must be true or false"):
        flags.set_override(conn, "new-flow", subject_type="site", subject_code="NORTH", enabled=1)  # type: ignore[arg-type]


def test_flag_update_description_and_history_pagination(conn: sqlite3.Connection) -> None:
    flags.create_flag(conn, "new-flow", description="first")
    updated = flags.update_flag(conn, "new-flow", description="second")
    assert updated["changed"] == ["description"] and updated["enabled"] is False
    assert flags.update_flag(conn, "new-flow", description="second")["changed"] == []
    for percent in (10, 20, 30):
        flags.update_flag(conn, "new-flow", rollout_percent=percent)
    entries = [
        e for o in (0, 2, 4) for e in flags.flag_history(conn, "new-flow", limit=2, offset=o)
    ]
    assert [entry["action"] for entry in entries] == ["updated"] * 4 + ["created"]
    assert entries[0]["detail"]["rollout_percent"] == {"from": 20, "to": 30}
    with pytest.raises(ValidationError, match="limit"):
        flags.flag_history(conn, "new-flow", limit=0)
    with pytest.raises(NotFoundError, match="feature flag"):
        flags.flag_history(conn, "missing")
    # List pagination tiles by key; evaluate_all judges every flag.
    for key in ("c-flag", "a-flag", "b-flag"):
        flags.create_flag(conn, key, enabled=key != "b-flag", rollout_percent=100)
    listed = flags.list_flags(conn, limit=2, offset=0) + flags.list_flags(conn, limit=2, offset=2)
    assert [entry["key"] for entry in listed] == ["a-flag", "b-flag", "c-flag", "new-flow"]
    assert [entry["key"] for entry in flags.list_flags(conn, enabled=True)] == ["a-flag", "c-flag"]
    with pytest.raises(ValidationError, match="enabled must be true or false"):
        flags.list_flags(conn, enabled=1)  # type: ignore[arg-type]
    judged = flags.evaluate_all(conn, customer_code="ACME")
    assert [(entry["key"], entry["reason"]) for entry in judged] == [
        ("a-flag", "enabled"),
        ("b-flag", "flag_disabled"),
        ("c-flag", "enabled"),
        ("new-flow", "flag_disabled"),
    ]


def test_seeded_rollout_monotonicity_ladder(conn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    subjects = [f"subject-{rng.randrange(10**6)}" for _ in range(120)]
    flags.create_flag(conn, "new-flow", enabled=True, rollout_percent=0)
    previous: set[str] = set()
    for percent in (0, 1, 10, 25, 50, 75, 90, 99, 100):
        flags.update_flag(conn, "new-flow", rollout_percent=percent)
        inside = {s for s in subjects if flags.evaluate(conn, "new-flow", subject=s)["enabled"]}
        assert previous <= inside  # raising the percent only adds
        if percent < 100:
            assert inside == {s for s in subjects if flags.bucket_for("new-flow", s) < percent}
        else:
            assert inside == set(subjects)
        previous = inside


def test_seeded_override_precedence_model(conn: sqlite3.Connection) -> None:
    rng = random.Random(4242)
    sites, customers = ["NORTH", "SOUTH"], ["ACME", "GLOBEX"]
    for trial in range(30):
        key = f"flag-{trial}"
        master, percent = rng.random() < 0.5, rng.choice([0, 25, 50, 100])
        flags.create_flag(conn, key, enabled=master, rollout_percent=percent)
        overrides: dict[tuple[str, str], bool] = {}
        for subject_type, codes in (("site", sites), ("customer", customers)):
            for code in codes:
                if rng.random() < 0.4:
                    forced = rng.random() < 0.5
                    flags.set_override(
                        conn, key, subject_type=subject_type, subject_code=code, enabled=forced
                    )
                    overrides[(subject_type, code)] = forced
        site, customer = rng.choice(sites), rng.choice(customers)
        result = flags.evaluate(conn, key, site_code=site, customer_code=customer)
        if ("customer", customer) in overrides:
            expected = overrides[("customer", customer)]
            reason = f"customer_override_{'on' if expected else 'off'}"
        elif ("site", site) in overrides:
            expected = overrides[("site", site)]
            reason = f"site_override_{'on' if expected else 'off'}"
        elif not master:
            expected, reason = False, "flag_disabled"
        elif percent >= 100:
            expected, reason = True, "enabled"
        else:
            expected = flags.bucket_for(key, customer) < percent
            reason = "rollout_in" if expected else "rollout_out"
        assert (result["enabled"], result["reason"]) == (expected, reason), (trial, result)
