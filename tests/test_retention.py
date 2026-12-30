"""Service tests for data-retention policies and sweeps."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import retention
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.retention_schema import apply_retention_schema

NOW = "2026-12-26T00:00:00Z"
# 90 days before NOW; rows strictly older than this are eligible.
CUTOFF = "2026-09-27T00:00:00Z"
OLD = "2026-09-26T23:59:59Z"


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_retention_schema(conn)
    yield conn


def seed_portal(conn: sqlite3.Connection, accessed_at: str, outcome: str = "granted") -> None:
    conn.execute(
        "INSERT INTO portal_access_log (scope, resource, outcome, reason, accessed_at) "
        "VALUES ('invoices', 'INV-1', ?, ?, ?)",
        (outcome, "" if outcome == "granted" else "expired", accessed_at),
    )
    conn.commit()


def seed_attempt(conn: sqlite3.Connection, delivery_status: str, attempted_at: str) -> int:
    cursor = conn.execute(
        "INSERT INTO webhook_subscriptions "
        "(name, url, secret_prefix, secret_hash, event_prefixes, created_at, updated_at) "
        "VALUES (?, 'https://example.com/hook', 'abc123', ?, 'invoice', ?, ?)",
        (f"sub-{delivery_status}-{attempted_at}", "a" * 64, NOW, NOW),
    )
    sub_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO webhook_deliveries "
        "(subscription_id, event_type, payload, status, attempt_count, created_at, "
        "delivered_at) VALUES (?, 'invoice.issued', '{}', ?, 1, ?, ?)",
        (
            sub_id,
            delivery_status,
            NOW,
            NOW if delivery_status == "delivered" else "",
        ),
    )
    delivery_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO webhook_delivery_attempts "
        "(delivery_id, attempt_no, outcome, status_code, attempted_at) "
        "VALUES (?, 1, ?, 200, ?)",
        (delivery_id, "delivered" if delivery_status == "delivered" else "failed", attempted_at),
    )
    conn.commit()
    return delivery_id


def seed_reading(conn: sqlite3.Connection, recorded_at: str) -> None:
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ-01', 'Freezer', 'freezer', "
        "-25000, -18000, -22000, ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO sensors (chamber_id, code, created_at) VALUES (1, 'S-01', ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO readings (sensor_id, recorded_at, temp_milli) VALUES (1, ?, -22000)",
        (recorded_at,),
    )
    conn.commit()


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("retention_sweeps", "retention_policies"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="retention tables are missing"):
        retention.list_policies(conn)
    apply_retention_schema(conn)
    apply_retention_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE retention_sweeps")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_retention_schema(conn)


def test_policy_lifecycle_and_audit(rconn: sqlite3.Connection) -> None:
    created = retention.set_policy(
        rconn,
        target="portal_access_log",
        retain_days=90,
        note="security review",
        at=NOW,
        actor="ops",
    )
    assert created["configured"] is True
    assert created["status"] == "active"
    assert created["retain_days"] == 90
    assert created["archive_only"] is False

    paused = retention.pause_policy(rconn, "portal_access_log", at=NOW, actor="ops")
    assert paused["status"] == "paused"
    # Updating the horizon does not re-arm a paused policy.
    updated = retention.set_policy(
        rconn, target="portal_access_log", retain_days=30, at=NOW, actor="ops"
    )
    assert updated["retain_days"] == 30
    assert updated["status"] == "paused"
    resumed = retention.resume_policy(rconn, "portal_access_log", at=NOW, actor="ops")
    assert resumed["status"] == "active"
    # Idempotent transitions do not fail.
    assert retention.resume_policy(rconn, "portal_access_log")["status"] == "active"

    actions = [
        row[0]
        for row in rconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'retention_policy' ORDER BY id"
        )
    ]
    assert actions == [
        "retention.policy_set",
        "retention.policy_paused",
        "retention.policy_set",
        "retention.policy_active",
    ]


def test_unconfigured_targets_are_listed(rconn: sqlite3.Connection) -> None:
    listed = retention.list_policies(rconn, at=NOW)
    assert [entry["target"] for entry in listed] == list(retention.TARGETS)
    assert all(entry["configured"] is False for entry in listed)
    assert all(entry["eligible_rows"] is None for entry in listed)
    readings = listed[-1]
    assert readings["archive_only"] is True
    assert readings["deletable"] is False
    assert retention.get_policy(rconn, "readings")["configured"] is False
    with pytest.raises(NotFoundError):
        retention.pause_policy(rconn, "readings")


def test_preview_counts_and_boundary(rconn: sqlite3.Connection) -> None:
    seed_portal(rconn, OLD)
    seed_portal(rconn, CUTOFF)  # exactly retain_days old: kept
    seed_portal(rconn, NOW, outcome="denied")
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)

    preview = retention.preview(rconn, at=NOW)
    assert preview["dry_run"] is True
    assert preview["total_eligible_deletable"] == 1
    entry = preview["targets"][0]
    assert entry["cutoff_at"] == CUTOFF
    assert entry["total_rows"] == 3
    assert entry["eligible_rows"] == 1
    assert entry["oldest_at"] == OLD
    assert entry["action"] == "delete"
    assert count(rconn, "portal_access_log") == 3  # dry run deleted nothing


def test_preview_what_if_without_policy(rconn: sqlite3.Connection) -> None:
    seed_reading(rconn, OLD)
    preview = retention.preview(rconn, target="readings", retain_days=90, at=NOW)
    entry = preview["targets"][0]
    assert entry["action"] == "archive_only"
    assert entry["eligible_rows"] == 1
    assert preview["total_eligible_deletable"] == 0
    with pytest.raises(StateError, match="no retention policy"):
        retention.preview(rconn, target="readings", at=NOW)
    with pytest.raises(StateError, match="single target"):
        retention.preview(rconn, retain_days=90, at=NOW)


def test_sweep_deletes_in_batches_and_ledgers(rconn: sqlite3.Connection) -> None:
    for _ in range(5):
        seed_portal(rconn, OLD)
    seed_portal(rconn, NOW)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)

    result = retention.sweep(rconn, batch_size=2, note="quarterly", at=NOW, actor="ops")
    assert result["total_deleted"] == 5
    entry = result["targets"][0]
    assert entry["status"] == "swept"
    assert entry["rows_deleted"] == 5
    assert entry["batches"] == 3
    assert entry["truncated"] is False
    assert count(rconn, "portal_access_log") == 1

    ledger = retention.list_sweeps(rconn)
    assert len(ledger) == 1
    assert ledger[0]["id"] == entry["sweep_id"]
    assert ledger[0]["cutoff_at"] == CUTOFF
    assert ledger[0]["rows_deleted"] == 5
    assert ledger[0]["note"] == "quarterly"
    assert ledger[0]["swept_by"] == "ops"
    audit_actions = [row[0] for row in rconn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert "retention.sweep" in audit_actions

    # A second sweep finds nothing and still ledgers the run.
    again = retention.sweep(rconn, target="portal_access_log", at=NOW)
    assert again["total_deleted"] == 0
    assert again["targets"][0]["batches"] == 0
    assert len(retention.list_sweeps(rconn)) == 2


def test_sweep_batch_cap_truncates(rconn: sqlite3.Connection) -> None:
    for _ in range(5):
        seed_portal(rconn, OLD)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    result = retention.sweep(rconn, batch_size=2, max_batches=1, at=NOW)
    entry = result["targets"][0]
    assert entry["rows_deleted"] == 2
    assert entry["truncated"] is True
    assert count(rconn, "portal_access_log") == 3


def test_webhook_attempts_only_when_delivery_terminal(rconn: sqlite3.Connection) -> None:
    seed_attempt(rconn, "delivered", OLD)
    seed_attempt(rconn, "failed", OLD)
    seed_attempt(rconn, "pending", OLD)  # retry evidence: stays
    seed_attempt(rconn, "delivered", NOW)
    retention.set_policy(rconn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    preview = retention.preview(rconn, at=NOW)
    assert preview["targets"][0]["eligible_rows"] == 2
    result = retention.sweep(rconn, at=NOW)
    assert result["total_deleted"] == 2
    remaining = [
        row[0]
        for row in rconn.execute(
            "SELECT d.status FROM webhook_delivery_attempts a "
            "JOIN webhook_deliveries d ON d.id = a.delivery_id ORDER BY a.id"
        )
    ]
    assert remaining == ["pending", "delivered"]


def test_readings_are_never_deleted(rconn: sqlite3.Connection) -> None:
    seed_reading(rconn, OLD)
    retention.set_policy(rconn, target="readings", retain_days=90, at=NOW)
    result = retention.sweep(rconn, at=NOW)
    entry = result["targets"][0]
    assert entry["status"] == "skipped"
    assert entry["reason"] == "archive_only"
    assert entry["eligible_rows"] == 1
    assert result["total_deleted"] == 0
    assert count(rconn, "readings") == 1
    assert retention.list_sweeps(rconn) == []


def test_paused_policy_is_skipped(rconn: sqlite3.Connection) -> None:
    seed_portal(rconn, OLD)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    retention.pause_policy(rconn, "portal_access_log", at=NOW)
    # Sweep-all only considers active policies.
    assert retention.sweep(rconn, at=NOW)["targets"] == []
    # Naming the paused target reports the skip explicitly.
    result = retention.sweep(rconn, target="portal_access_log", at=NOW)
    assert result["targets"][0]["reason"] == "paused"
    assert count(rconn, "portal_access_log") == 1
    preview = retention.preview(rconn, at=NOW)
    assert preview["targets"][0]["action"] == "paused"
    assert preview["total_eligible_deletable"] == 0


def test_missing_target_table_is_reported_not_raised(rconn: sqlite3.Connection) -> None:
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    rconn.execute("DROP TABLE portal_access_log")
    rconn.commit()
    preview = retention.preview(rconn, at=NOW)
    assert preview["targets"][0]["present"] is False
    assert preview["targets"][0]["action"] == "table_missing"
    result = retention.sweep(rconn, at=NOW)
    assert result["targets"][0]["reason"] == "table_missing"


def test_allowlist_and_validation(rconn: sqlite3.Connection) -> None:
    # The audit log and financial tables are unreachable by design.
    for forbidden in ("audit_log", "invoices", "payments", "customers"):
        with pytest.raises(ValidationError, match="target must be one of"):
            retention.set_policy(rconn, target=forbidden, retain_days=90)
    with pytest.raises(ValidationError):
        retention.set_policy(rconn, target="portal_access_log", retain_days=0)
    with pytest.raises(ValidationError):
        retention.set_policy(rconn, target="portal_access_log", retain_days=True)  # type: ignore[arg-type]
    with pytest.raises(StateError, match="no retention policy"):
        retention.sweep(rconn, target="portal_access_log", at=NOW)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    with pytest.raises(ValidationError):
        retention.sweep(rconn, batch_size=0, at=NOW)
    with pytest.raises(ValidationError, match="in the future"):
        retention.sweep(rconn, at="2999-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        retention.sweep(rconn, at="")  # type: ignore[arg-type]
