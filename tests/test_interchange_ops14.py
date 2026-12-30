"""Snapshot v19 completeness: operators, sessions, and feature flags."""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import flags, interchange, observability, sessions, transfer
from frostline.errors import ValidationError
from frostline.timeutil import format_ts, now_ts, parse_ts
from helpers import seed_customer

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ENTITIES = (
    "operators",
    "operator_sessions",
    "login_attempts",
    "feature_flags",
    "feature_flag_overrides",
    "feature_flag_history",
)
PLAINTEXTS: dict[str, str] = {}


def _at(minutes: int) -> str:
    return format_ts(parse_ts(now_ts()) + timedelta(minutes=minutes))


def seed_ops14(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO sites (code, name, created_at) VALUES ('NORTH', 'North store', ?)",
        (now_ts(),),
    )
    seed_customer(conn, "ACME")
    conn.commit()

    sessions.create_operator(
        conn,
        "sam.reed",
        "test-sam-password-1",
        role="admin",
        display_name="Sam Reed",
        actor="ops",
    )
    PLAINTEXTS["sam.reed"] = "test-sam-password-1"
    sessions.create_operator(conn, "lee.park", "test-lee-password-1", actor="ops")
    PLAINTEXTS["lee.park"] = "test-lee-password-1"
    sessions.create_operator(conn, "old.hand", "test-old-password-1", role="viewer", actor="ops")
    sessions.disable_operator(conn, "old.hand", reason="left the company", actor="ops")

    granted = sessions.login(conn, "sam.reed", PLAINTEXTS["sam.reed"], valid_hours=8, at=_at(5))
    assert granted["ok"] is True
    PLAINTEXTS["session"] = granted["session_token"]
    denied = sessions.login(conn, "lee.park", "test-wrong-password", valid_hours=8, at=_at(6))
    assert denied["reason"] == "bad_password"
    ghost = sessions.login(conn, "ghost.user", "test-ghost-password", valid_hours=8, at=_at(7))
    assert ghost["reason"] == "unknown_user"
    lee = sessions.login(conn, "lee.park", PLAINTEXTS["lee.park"], valid_hours=8, at=_at(8))
    assert lee["ok"] is True
    assert sessions.logout(conn, lee["session_token"], at=_at(9))["ok"] is True

    flags.create_flag(
        conn,
        "new-picking-flow",
        description="Wave picking v2",
        enabled=True,
        rollout_percent=25,
        actor="ops",
    )
    flags.set_override(
        conn,
        "new-picking-flow",
        subject_type="site",
        subject_code="NORTH",
        enabled=True,
        actor="ops",
    )
    flags.set_override(
        conn,
        "new-picking-flow",
        subject_type="customer",
        subject_code="ACME",
        enabled=False,
        actor="ops",
    )
    flags.update_flag(conn, "new-picking-flow", rollout_percent=50, actor="lee")
    flags.create_flag(conn, "legacy-report", actor="ops")
    flags.set_override(
        conn, "legacy-report", subject_type="site", subject_code="NORTH", enabled=True, actor="ops"
    )
    flags.remove_override(
        conn, "legacy-report", subject_type="site", subject_code="NORTH", actor="ops"
    )


def _assert_restored_ops14(fresh: sqlite3.Connection, snapshot: dict) -> None:
    restored = interchange.export_snapshot(fresh)
    for entity in (
        "login_attempts",
        "feature_flags",
        "feature_flag_overrides",
        "feature_flag_history",
    ):
        assert restored[entity] == snapshot[entity], entity
    # Already-disabled operators and revoked sessions restore
    # exactly; live ones restore disabled/dead under a marker.
    old = next(r for r in restored["operators"] if r["username"] == "old.hand")
    assert old == next(r for r in snapshot["operators"] if r["username"] == "old.hand")
    sam = next(r for r in restored["operators"] if r["username"] == "sam.reed")
    assert sam["status"] == "disabled"
    assert sam["disabled_by"] == "snapshot-restore"
    assert sam["role"] == "admin"
    assert all(r["status"] == "revoked" for r in restored["operator_sessions"])
    marker = fresh.execute(
        "SELECT password_hash FROM operators WHERE username = 'sam.reed'"
    ).fetchone()[0]
    assert str(marker).startswith("snapshot-restored-")

    # No credential travelled: the password is refused as a
    # disabled account and the session token is unknown.
    denied = sessions.login(fresh, "sam.reed", PLAINTEXTS["sam.reed"], valid_hours=8, at=_at(30))
    assert denied["ok"] is False
    assert denied["reason"] == "disabled"
    unknown = sessions.verify_session(fresh, PLAINTEXTS["session"], at=_at(30))
    assert unknown["ok"] is False
    assert unknown["reason"] == "unknown_session"
    report = backup_module.doctor(fresh, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "operator_credential_not_restored" in names
    assert "operator_incoherent" not in names
    assert "operator_session_incoherent" not in names
    assert "login_attempt_incoherent" not in names
    assert "feature_flag_incoherent" not in names


def test_snapshot_v19_round_trip_ops14(conn: sqlite3.Connection) -> None:
    seed_ops14(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["operators"] == 3
    assert snapshot["counts"]["operator_sessions"] == 2
    assert snapshot["counts"]["login_attempts"] == 4
    assert snapshot["counts"]["feature_flags"] == 2
    assert snapshot["counts"]["feature_flag_overrides"] == 2
    assert snapshot["counts"]["feature_flag_history"] == 7
    dumped = json.dumps(snapshot)
    for plaintext in PLAINTEXTS.values():
        assert plaintext not in dumped
    assert "password_hash" not in dumped
    assert "token_hash" not in dumped
    assert "pbkdf2" not in dumped

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        for entity, created in (
            ("operators", 3),
            ("operator_sessions", 2),
            ("login_attempts", 4),
            ("feature_flags", 2),
            ("feature_flag_overrides", 2),
            ("feature_flag_history", 7),
        ):
            assert summary["counts"][entity]["created"] == created, entity

        _assert_restored_ops14(fresh, snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["operators"]["updated"] == 3
        assert converged["counts"]["operator_sessions"]["updated"] == 2
        assert converged["counts"]["login_attempts"]["updated"] == 4
        assert converged["counts"]["feature_flag_history"]["updated"] == 7
        # Updating a marker record never re-enables it.
        assert sessions.get_operator(fresh, "sam.reed")["status"] == "disabled"

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["operators"]["skipped"] == 3
        assert skipped["counts"]["login_attempts"]["skipped"] == 4
        assert skipped["counts"]["feature_flag_overrides"]["skipped"] == 2

        # The recovery path: reset the password, re-enable, sign in.
        sessions.reset_password(fresh, "sam.reed", "test-reset-password-1", actor="ops")
        sessions.enable_operator(fresh, "sam.reed", actor="ops")
        granted = sessions.login(
            fresh, "sam.reed", "test-reset-password-1", valid_hours=8, at=_at(40)
        )
        assert granted["ok"] is True
    finally:
        fresh.close()

    # Reconciling against the origin never kills the live
    # password or session.
    reconciled = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert reconciled["applied"] is True, reconciled["errors"]
    assert sessions.get_operator(conn, "sam.reed")["status"] == "active"
    assert sessions.verify_session(conn, PLAINTEXTS["session"], at=_at(30))["ok"] is True
    assert (
        sessions.login(conn, "sam.reed", PLAINTEXTS["sam.reed"], valid_hours=8, at=_at(31))["ok"]
        is True
    )


def test_snapshot_v18_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 18,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops14_operator_guards(conn: sqlite3.Connection) -> None:
    seed_ops14(conn)
    snapshot = interchange.export_snapshot(conn)

    def smuggled_hash(document: dict) -> None:
        document["operators"][0]["password_hash"] = "pbkdf2_sha256$1$aa$bb"

    assert "credential material" in _rejected_fresh(snapshot, smuggled_hash)

    def lookalike_name(document: dict) -> None:
        row = next(r for r in document["operators"] if r["username"] == "sam.reed")
        row["display_name"] = "fls_AbCd1234EfGh5678"

    assert "credential material" in _rejected_fresh(snapshot, lookalike_name)

    def lockout_mismatch(document: dict) -> None:
        row = next(r for r in document["operators"] if r["username"] == "sam.reed")
        row["failed_attempts"] = 5

    assert "lockout evidence" in _rejected_fresh(snapshot, lockout_mismatch)

    def active_with_disable_stamp(document: dict) -> None:
        row = next(r for r in document["operators"] if r["username"] == "sam.reed")
        row["disabled_at"] = row["created_at"]

    assert "disable stamps" in _rejected_fresh(snapshot, active_with_disable_stamp)

    def smuggled_token(document: dict) -> None:
        document["operator_sessions"][0]["token_hash"] = "a" * 64

    assert "credential material" in _rejected_fresh(snapshot, smuggled_token)

    def session_born_expired(document: dict) -> None:
        document["operator_sessions"][0]["expires_at"] = document["operator_sessions"][0][
            "created_at"
        ]

    assert "issued lifetime" in _rejected_fresh(snapshot, session_born_expired)

    def unknown_user_named(document: dict) -> None:
        row = next(r for r in document["login_attempts"] if r["reason"] == "unknown_user")
        row["operator_username"] = "sam.reed"

    assert "unknown user" in _rejected_fresh(snapshot, unknown_user_named)

    def success_with_reason(document: dict) -> None:
        row = next(r for r in document["login_attempts"] if r["outcome"] == "success")
        row["reason"] = "bad_password"

    assert "succeeded but carries" in _rejected_fresh(snapshot, success_with_reason)


def test_snapshot_ops14_flag_guards(conn: sqlite3.Connection) -> None:
    seed_ops14(conn)
    snapshot = interchange.export_snapshot(conn)

    def rollout_over(document: dict) -> None:
        document["feature_flags"][0]["rollout_percent"] = 101

    assert "rollout_percent" in _rejected_fresh(snapshot, rollout_over)

    def missing_subject(document: dict) -> None:
        row = next(r for r in document["feature_flag_overrides"] if r["subject_type"] == "customer")
        row["subject_code"] = "NOPE"

    assert "customer" in _rejected_fresh(snapshot, missing_subject)

    def missing_flag(document: dict) -> None:
        document["feature_flags"] = [
            r for r in document["feature_flags"] if r["key"] != "legacy-report"
        ]
        document["counts"]["feature_flags"] -= 1

    assert "feature flag" in _rejected_fresh(snapshot, missing_flag)

    def detail_not_canonical(document: dict) -> None:
        document["feature_flag_history"][0]["detail"] = '{"rollout_percent": 25, "enabled": true}'

    assert "canonical JSON" in _rejected_fresh(snapshot, detail_not_canonical)

    def bogus_action(document: dict) -> None:
        document["feature_flag_history"][0]["action"] = "exploded"

    assert "action" in _rejected_fresh(snapshot, bogus_action)


def test_snapshot_ops14_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops14(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "feature_flag_history",
        "feature_flag_overrides",
        "feature_flags",
        "login_attempts",
        "operator_sessions",
        "operators",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="operators"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="operators"):
        transfer.export_csv(conn, "operators")


def test_ops14_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops14(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "operator_incoherent" not in names
    assert "operator_credential_not_restored" not in names
    assert "operator_session_incoherent" not in names
    assert "login_attempt_incoherent" not in names
    assert "feature_flag_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["operators_alerts"]["status"] == "ok"
    assert checks["feature_flags_alerts"]["status"] == "ok"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
        for plaintext in PLAINTEXTS.values():
            assert plaintext not in text
    operators_csv = transfer.export_csv(conn, "operators")
    assert "password_hash" not in operators_csv.splitlines()[0]
    assert "sam.reed" in operators_csv
    sessions_csv = transfer.export_csv(conn, "operator_sessions")
    assert "token_hash" not in sessions_csv.splitlines()[0]
    flags_csv = transfer.export_csv(conn, "feature_flags")
    assert "new-picking-flow" in flags_csv

    # An override pinned to a closed customer needs attention.
    conn.execute("UPDATE customers SET status = 'closed' WHERE code = 'ACME'")
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "feature_flag_override_closed_subject" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["feature_flags_alerts"]["status"] == "degraded"
    assert checks["feature_flags_alerts"]["closed_subject_overrides"] == 1

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE operators SET failed_attempts = 5 WHERE username = 'sam.reed';
        UPDATE operator_sessions SET revoked_by = 'mallory'
            WHERE status = 'active';
        UPDATE login_attempts SET username = 'lee.park'
            WHERE outcome = 'success' AND username = 'sam.reed';
        UPDATE feature_flag_overrides SET subject_code = 'NOPE'
            WHERE subject_type = 'customer';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "operator_incoherent" in names
    assert "operator_session_incoherent" in names
    assert "login_attempt_incoherent" in names
    assert "feature_flag_incoherent" in names
