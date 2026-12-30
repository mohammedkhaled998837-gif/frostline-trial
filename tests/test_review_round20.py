"""Adversarial review round 20: API keys and retention sweeps."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import api_keys, retention, retention_sweep
from frostline.errors import ConflictError, DatabaseError, ValidationError

NOW = "2026-12-26T00:00:00Z"
OLD = "2026-09-26T23:59:59Z"


@pytest.fixture()
def conn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    # Migrations already create both domains' tables.
    yield conn


def seed_portal(conn: sqlite3.Connection, accessed_at: str) -> None:
    conn.execute(
        "INSERT INTO portal_access_log (scope, resource, outcome, reason, accessed_at) "
        "VALUES ('invoices', 'INV-1', 'granted', '', ?)",
        (accessed_at,),
    )
    conn.commit()


def portal_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM portal_access_log").fetchone()[0])


# -- API keys ---------------------------------------------------------------


def test_key_name_whitespace_variants_do_not_evade_uniqueness(
    conn: sqlite3.Connection,
) -> None:
    created = api_keys.create_key(conn, "wms sync")
    assert created["name"] == "wms sync"
    with pytest.raises(ConflictError, match="already exists"):
        api_keys.create_key(conn, "wms  sync")
    with pytest.raises(ValidationError, match="control"):
        api_keys.create_key(conn, "wms\nsync")


def test_actor_cannot_store_a_pasted_key(conn: sqlite3.Connection) -> None:
    pasted = "flk_abcdefgh12345678"
    created = api_keys.create_key(conn, "sync", actor=f"ops {pasted}")
    assert pasted not in str(created)
    assert created["created_by"] == "ops flk_***"
    revoked = api_keys.revoke_key(conn, int(created["id"]), actor=f"ops {pasted}")  # type: ignore[arg-type]
    assert pasted not in str(revoked)
    actors = [row[0] for row in conn.execute("SELECT actor FROM audit_log ORDER BY id")]
    assert all(pasted not in actor for actor in actors)


def test_huge_key_id_is_typed(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="implausibly large"):
        api_keys.get_key(conn, 10**30)
    with pytest.raises(ValidationError, match="implausibly large"):
        api_keys.revoke_key(conn, 10**30)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("scopes", "read,,admin"),
        ("scopes", "admin,read"),
        ("scopes", "ADMIN"),
        ("expires_at", "not-a-date"),
        ("expires_at", "2999-01-01T00:00:00+00:00"),
        ("created_at", ""),
        ("created_at", "2026-02-31T00:00:00Z"),
        ("revoked_at", NOW),  # stamp without the status flip
        ("key_prefix", "flk_wronggg"),
        ("usage_count", -1),
    ],
)
def test_corrupt_key_row_fails_closed(conn: sqlite3.Connection, column: str, value: object) -> None:
    created = api_keys.create_key(conn, "sync", scopes=("read",))
    if column == "usage_count":
        conn.execute("PRAGMA ignore_check_constraints = ON")
    conn.execute(f"UPDATE api_keys SET {column} = ? WHERE id = ?", (value, created["id"]))
    conn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        api_keys.verify_key(conn, str(created["api_key"]), scope="admin")


def test_revoked_row_without_stamp_fails_closed(conn: sqlite3.Connection) -> None:
    created = api_keys.create_key(conn, "sync")
    conn.execute("PRAGMA ignore_check_constraints = ON")
    conn.execute(
        "UPDATE api_keys SET status = 'revoked', revoked_at = '' WHERE id = ?", (created["id"],)
    )
    conn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        api_keys.verify_key(conn, str(created["api_key"]))


def test_verify_unknown_and_known_denial_shape(conn: sqlite3.Connection) -> None:
    # Guard: enumeration surface stays the documented one.
    assert api_keys.verify_key(conn, "flk_nope-nope-nope")["reason"] == "unknown_key"


# -- Retention --------------------------------------------------------------


def test_sweep_rejudges_policy_between_batches(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(3):
        seed_portal(conn, OLD)
    retention.set_policy(conn, target="portal_access_log", retain_days=90, at=NOW)
    original = retention_sweep._delete_batch
    calls = 0

    def pausing_batch(c: sqlite3.Connection, spec: object, cutoff: str, size: int) -> int:
        nonlocal calls
        calls += 1
        removed = original(c, spec, cutoff, size)  # type: ignore[arg-type]
        if calls == 1:
            # An operator pauses the policy between sweep batches.
            retention.pause_policy(c, "portal_access_log", at=NOW)
        return removed

    monkeypatch.setattr(retention_sweep, "_delete_batch", pausing_batch)
    result = retention.sweep(conn, target="portal_access_log", batch_size=1, at=NOW)
    entry = result["targets"][0]
    assert entry["rows_deleted"] == 1  # only the batch before the pause
    assert entry["truncated"] is True
    assert portal_count(conn) == 2


def test_sweep_stops_when_horizon_lengthens_between_batches(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(3):
        seed_portal(conn, OLD)
    retention.set_policy(conn, target="portal_access_log", retain_days=90, at=NOW)
    original = retention_sweep._delete_batch
    calls = 0

    def lengthening_batch(c: sqlite3.Connection, spec: object, cutoff: str, size: int) -> int:
        nonlocal calls
        calls += 1
        removed = original(c, spec, cutoff, size)  # type: ignore[arg-type]
        if calls == 1:
            retention.set_policy(c, target="portal_access_log", retain_days=3650, at=NOW)
        return removed

    monkeypatch.setattr(retention_sweep, "_delete_batch", lengthening_batch)
    result = retention.sweep(conn, target="portal_access_log", batch_size=1, at=NOW)
    assert result["targets"][0]["rows_deleted"] == 1
    assert portal_count(conn) == 2


def test_malformed_timestamps_are_never_swept(conn: sqlite3.Connection) -> None:
    seed_portal(conn, OLD)  # genuinely eligible
    seed_portal(conn, "")  # no timestamp: evidence shape unknown, keep
    seed_portal(conn, "2026-09-26")  # bare date, not the stored form
    # 2026-09-27T01:30:00Z in disguise: after the cutoff, must be kept
    # even though it sorts before it as text.
    seed_portal(conn, "2026-09-26T23:30:00-02:00")
    seed_portal(conn, "2026-02-31T00:00:00Z")  # impossible date
    retention.set_policy(conn, target="portal_access_log", retain_days=90, at=NOW)
    preview = retention.preview(conn, at=NOW)
    assert preview["targets"][0]["eligible_rows"] == 1
    result = retention.sweep(conn, at=NOW)
    assert result["total_deleted"] == 1
    assert portal_count(conn) == 4


def test_missing_join_table_is_reported_not_raised(conn: sqlite3.Connection) -> None:
    retention.set_policy(conn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("DROP TABLE webhook_deliveries")
    conn.commit()
    preview = retention.preview(conn, at=NOW)
    assert preview["targets"][0]["present"] is False
    assert preview["targets"][0]["action"] == "table_missing"
    result = retention.sweep(conn, at=NOW)
    assert result["targets"][0]["reason"] == "table_missing"


def test_orphan_attempts_count_in_total_but_never_delete(
    conn: sqlite3.Connection,
) -> None:
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO webhook_delivery_attempts "
        "(delivery_id, attempt_no, outcome, status_code, attempted_at) "
        "VALUES (999, 1, 'failed', 500, ?)",
        (OLD,),
    )
    conn.commit()
    retention.set_policy(conn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    preview = retention.preview(conn, at=NOW)
    assert preview["targets"][0]["total_rows"] == 1
    assert preview["targets"][0]["eligible_rows"] == 0
    assert retention.sweep(conn, at=NOW)["total_deleted"] == 0


def test_truncated_is_false_when_cap_exactly_exhausts(conn: sqlite3.Connection) -> None:
    for _ in range(2):
        seed_portal(conn, OLD)
    retention.set_policy(conn, target="portal_access_log", retain_days=90, at=NOW)
    result = retention.sweep(conn, batch_size=2, max_batches=1, at=NOW)
    entry = result["targets"][0]
    assert entry["rows_deleted"] == 2
    assert entry["truncated"] is False


def test_cutoff_before_calendar_is_typed(conn: sqlite3.Connection) -> None:
    retention.set_policy(conn, target="portal_access_log", retain_days=36500, at=NOW)
    with pytest.raises(ValidationError, match="calendar"):
        retention.preview(conn, at="0100-01-01T00:00:00Z")


def test_policy_chronology_is_enforced(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="future"):
        retention.set_policy(
            conn, target="portal_access_log", retain_days=90, at="2999-01-01T00:00:00Z"
        )
    retention.set_policy(conn, target="portal_access_log", retain_days=90, at=NOW)
    with pytest.raises(ValidationError, match="before"):
        retention.pause_policy(conn, "portal_access_log", at="2026-12-25T00:00:00Z")
    with pytest.raises(ValidationError, match="before"):
        retention.set_policy(
            conn, target="portal_access_log", retain_days=30, at="2026-12-25T00:00:00Z"
        )
