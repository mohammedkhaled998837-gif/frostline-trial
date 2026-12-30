"""Service tests for feature flags."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import flags
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.flags_schema import apply_flags_schema
from frostline.timeutil import now_ts


@pytest.fixture()
def fconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_flags_schema(conn)
    conn.execute(
        "INSERT INTO sites (code, name, created_at) VALUES ('NORTH', 'North store', ?)",
        (now_ts(),),
    )
    conn.execute(
        "INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme Foods', ?)",
        (now_ts(),),
    )
    conn.commit()
    yield conn


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("feature_flag_history", "feature_flag_overrides", "feature_flags"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="feature flag tables are missing"):
        flags.create_flag(conn, "new-flow")
    apply_flags_schema(conn)
    apply_flags_schema(conn)  # second apply is a no-op
    assert flags.create_flag(conn, "new-flow")["key"] == "new-flow"


def test_create_defaults_off_and_audits(fconn: sqlite3.Connection) -> None:
    created = flags.create_flag(fconn, "New-Picking-Flow", description="Wave picking v2")
    assert created["key"] == "new-picking-flow"  # canonical lowercase
    assert created["enabled"] is False
    assert created["rollout_percent"] == 0
    assert flags.get_flag(fconn, "NEW-PICKING-FLOW")["overrides"] == []
    audit = fconn.execute("SELECT action FROM audit_log WHERE entity = 'feature_flag'").fetchall()
    assert [entry["action"] for entry in audit] == ["flag.created"]
    history = flags.flag_history(fconn, "new-picking-flow")
    assert [entry["action"] for entry in history] == ["created"]


def test_create_validation(fconn: sqlite3.Connection) -> None:
    for bad_key in ("", "1st-flag", "has space", "UPPER ok?", "-leading", "x" * 81):
        with pytest.raises(ValidationError, match="flag key must"):
            flags.create_flag(fconn, bad_key)
    with pytest.raises(ValidationError, match="rollout_percent must be between"):
        flags.create_flag(fconn, "ok-key", rollout_percent=101)
    with pytest.raises(ValidationError, match="rollout_percent must be a whole number"):
        flags.create_flag(fconn, "ok-key", rollout_percent=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="enabled must be true or false"):
        flags.create_flag(fconn, "ok-key", enabled=1)  # type: ignore[arg-type]
    flags.create_flag(fconn, "ok-key")
    with pytest.raises(ConflictError, match="already exists"):
        flags.create_flag(fconn, "OK-KEY")


def test_update_records_only_real_changes(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow")
    updated = flags.update_flag(fconn, "new-flow", enabled=True, rollout_percent=25, actor="ops")
    assert updated["enabled"] is True
    assert updated["rollout_percent"] == 25
    assert updated["changed"] == ["enabled", "rollout_percent"]
    assert updated["updated_by"] == "ops"
    again = flags.update_flag(fconn, "new-flow", enabled=True, rollout_percent=25)
    assert again["changed"] == []
    history = flags.flag_history(fconn, "new-flow")
    assert [entry["action"] for entry in history] == ["updated", "created"]
    assert history[0]["detail"]["rollout_percent"] == {"from": 0, "to": 25}
    with pytest.raises(NotFoundError, match="feature flag"):
        flags.update_flag(fconn, "nope", enabled=True)


def test_evaluate_master_switch_and_unknown(fconn: sqlite3.Connection) -> None:
    assert flags.evaluate(fconn, "missing") == {
        "key": "missing",
        "enabled": False,
        "reason": "unknown_flag",
        "bucket": None,
    }
    flags.create_flag(fconn, "new-flow", rollout_percent=100)
    result = flags.evaluate(fconn, "new-flow", subject="worker-1")
    assert result["enabled"] is False and result["reason"] == "flag_disabled"
    flags.update_flag(fconn, "new-flow", enabled=True)
    result = flags.evaluate(fconn, "new-flow")
    assert result["enabled"] is True and result["reason"] == "enabled"


def test_rollout_is_deterministic_and_monotonic(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow", enabled=True, rollout_percent=50)
    subjects = [f"subject-{number}" for number in range(200)]
    inside = {
        subject
        for subject in subjects
        if flags.evaluate(fconn, "new-flow", subject=subject)["enabled"]
    }
    # Roughly half, and exactly the subjects whose bucket is below 50.
    assert 60 <= len(inside) <= 140
    assert inside == {s for s in subjects if flags.bucket_for("new-flow", s) < 50}
    # Same answer every time, and raising the percent only adds.
    flags.update_flag(fconn, "new-flow", rollout_percent=75)
    wider = {
        subject
        for subject in subjects
        if flags.evaluate(fconn, "new-flow", subject=subject)["enabled"]
    }
    assert inside < wider
    flags.update_flag(fconn, "new-flow", rollout_percent=0)
    assert not any(
        flags.evaluate(fconn, "new-flow", subject=subject)["enabled"] for subject in subjects
    )
    # No subject to bucket below 100% is off, with the reason named.
    flags.update_flag(fconn, "new-flow", rollout_percent=50)
    result = flags.evaluate(fconn, "new-flow")
    assert result["enabled"] is False and result["reason"] == "rollout_no_subject"
    # The customer code buckets when no subject is named.
    by_customer = flags.evaluate(fconn, "new-flow", customer_code="ACME")
    assert by_customer["bucket"] == flags.bucket_for("new-flow", "ACME")
    assert by_customer["enabled"] is (by_customer["bucket"] < 50)


def test_overrides_win_and_customer_beats_site(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow")  # master off
    flags.set_override(
        fconn, "new-flow", subject_type="customer", subject_code="acme", enabled=True, actor="ops"
    )
    result = flags.evaluate(fconn, "new-flow", customer_code="ACME")
    assert result["enabled"] is True and result["reason"] == "customer_override_on"
    # Everyone else still sees the master switch.
    assert flags.evaluate(fconn, "new-flow", customer_code="OTHER")["reason"] == "flag_disabled"
    flags.set_override(fconn, "new-flow", subject_type="site", subject_code="NORTH", enabled=True)
    flags.set_override(
        fconn, "new-flow", subject_type="customer", subject_code="ACME", enabled=False
    )
    result = flags.evaluate(fconn, "new-flow", site_code="NORTH", customer_code="ACME")
    assert result["enabled"] is False and result["reason"] == "customer_override_off"
    result = flags.evaluate(fconn, "new-flow", site_code="NORTH")
    assert result["enabled"] is True and result["reason"] == "site_override_on"
    listed = flags.list_overrides(fconn, "new-flow")
    assert [(entry["subject_type"], entry["enabled"]) for entry in listed] == [
        ("customer", False),
        ("site", True),
    ]
    # Removing restores the underlying judgement; removing again is a no-op.
    removed = flags.remove_override(fconn, "new-flow", subject_type="customer", subject_code="ACME")
    assert removed["removed"] is True
    assert flags.evaluate(fconn, "new-flow", site_code="NORTH", customer_code="ACME")["enabled"]
    assert (
        flags.remove_override(fconn, "new-flow", subject_type="customer", subject_code="ACME")[
            "removed"
        ]
        is False
    )
    history = flags.flag_history(fconn, "new-flow")
    assert [entry["action"] for entry in history] == [
        "override_removed",
        "override_set",
        "override_set",
        "override_set",
        "created",
    ]


def test_override_subject_must_exist(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "new-flow")
    with pytest.raises(NotFoundError, match="customer"):
        flags.set_override(
            fconn, "new-flow", subject_type="customer", subject_code="GHOST", enabled=True
        )
    with pytest.raises(NotFoundError, match="site"):
        flags.set_override(
            fconn, "new-flow", subject_type="site", subject_code="GHOST", enabled=True
        )
    with pytest.raises(ValidationError, match="subject_type must be one of"):
        flags.set_override(
            fconn, "new-flow", subject_type="worker", subject_code="ACME", enabled=True
        )
    assert flags.list_overrides(fconn, "new-flow") == []


def test_list_and_evaluate_all(fconn: sqlite3.Connection) -> None:
    flags.create_flag(fconn, "b-flag", enabled=True, rollout_percent=100)
    flags.create_flag(fconn, "a-flag")
    assert [entry["key"] for entry in flags.list_flags(fconn)] == ["a-flag", "b-flag"]
    assert [entry["key"] for entry in flags.list_flags(fconn, enabled=True)] == ["b-flag"]
    assert [entry["key"] for entry in flags.list_flags(fconn, enabled=False)] == ["a-flag"]
    judged = flags.evaluate_all(fconn, subject="worker-1")
    assert [(entry["key"], entry["enabled"]) for entry in judged] == [
        ("a-flag", False),
        ("b-flag", True),
    ]
