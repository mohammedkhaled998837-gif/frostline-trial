"""Service tests for integration API keys."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import api_keys
from frostline.api_keys_schema import apply_api_keys_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    ValidationError,
)
from frostline.timeutil import format_ts, now_ts, parse_ts


@pytest.fixture()
def kconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_api_keys_schema(conn)
    yield conn


def issue(conn: sqlite3.Connection, name: str = "wms-sync", **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {"actor": "ops"}
    defaults.update(kwargs)
    return api_keys.create_key(conn, name, **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS api_keys")
    conn.commit()
    with pytest.raises(DatabaseError, match="api key tables are missing"):
        api_keys.create_key(conn, "wms-sync")
    apply_api_keys_schema(conn)
    apply_api_keys_schema(conn)  # second apply is a no-op
    assert issue(conn)["status"] == "active"


def test_create_shows_key_once_and_stores_only_hash(
    kconn: sqlite3.Connection,
) -> None:
    created = issue(kconn, scopes=("write", "read"), valid_days=180)
    key = str(created["api_key"])
    assert key.startswith("flk_")
    assert created["scopes"] == ["read", "write"]  # canonical hierarchy order
    assert created["status"] == "active"
    assert created["expired"] is False
    assert created["usage_count"] == 0
    assert created["key_prefix"] == key[:12]
    row = kconn.execute("SELECT * FROM api_keys").fetchone()
    assert row["key_hash"] == hashlib.sha256(key.encode()).hexdigest()
    assert key not in str(dict(row))
    fetched = api_keys.get_key(kconn, int(created["id"]))  # type: ignore[arg-type]
    assert "api_key" not in fetched
    assert "key_hash" not in fetched
    audit = kconn.execute("SELECT action FROM audit_log WHERE entity = 'api_key'").fetchall()
    assert [entry["action"] for entry in audit] == ["api_key.created"]


def test_create_validation(kconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="must not be empty"):
        issue(kconn, "   ")
    with pytest.raises(ValidationError, match="at least one scope"):
        issue(kconn, scopes=())
    with pytest.raises(ValidationError, match="scope must be one of"):
        issue(kconn, scopes=("everything",))
    with pytest.raises(ValidationError, match="scopes must be a list"):
        issue(kconn, scopes="read")
    with pytest.raises(ValidationError, match="either expires_at or valid_days"):
        issue(kconn, expires_at="2999-01-01T00:00:00Z", valid_days=30)
    with pytest.raises(ValidationError, match="born expired"):
        issue(kconn, expires_at="2000-01-01T00:00:00Z")
    with pytest.raises(ValidationError, match="valid_days must be between"):
        issue(kconn, valid_days=0)
    with pytest.raises(ValidationError, match="valid_days must be a whole number"):
        issue(kconn, valid_days=True)
    # Nothing was stored by the refused creations.
    assert api_keys.list_keys(kconn) == []


def test_names_are_unique_case_insensitively_and_never_recycled(
    kconn: sqlite3.Connection,
) -> None:
    created = issue(kconn, "WMS-Sync")
    with pytest.raises(ConflictError, match="already exists"):
        issue(kconn, "wms-sync")
    api_keys.revoke_key(kconn, int(created["id"]), reason="rotated")  # type: ignore[arg-type]
    with pytest.raises(ConflictError, match="never recycled"):
        issue(kconn, "WMS-SYNC")


def test_scope_hierarchy(kconn: sqlite3.Connection) -> None:
    reader = issue(kconn, "reader", scopes=("read",))
    writer = issue(kconn, "writer", scopes=("write",))
    admin = issue(kconn, "admin", scopes=("admin",))
    for created, allowed in (
        (reader, {"read"}),
        (writer, {"read", "write"}),
        (admin, {"read", "write", "admin"}),
    ):
        for scope in api_keys.SCOPES:
            result = api_keys.verify_key(kconn, str(created["api_key"]), scope=scope)
            assert result["ok"] is (scope in allowed), (created["name"], scope)
            if scope not in allowed:
                assert result["reason"] == "scope_not_granted"


def test_verify_counts_usage_and_stamps_last_used(
    kconn: sqlite3.Connection,
) -> None:
    created = issue(kconn)
    key = str(created["api_key"])
    first = api_keys.verify_key(kconn, key)
    second = api_keys.verify_key(kconn, f"  {key}  ")  # presentation is trimmed
    assert first["ok"] is True and first["usage_count"] == 1
    assert second["ok"] is True and second["usage_count"] == 2
    fetched = api_keys.get_key(kconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["usage_count"] == 2
    assert fetched["last_used_at"] != ""
    # A denied presentation spends nothing and does not rewind the stamp.
    denied = api_keys.verify_key(kconn, key, scope="admin")
    assert denied["ok"] is False and denied["usage_count"] == 2
    assert api_keys.get_key(kconn, int(created["id"]))["usage_count"] == 2  # type: ignore[arg-type]


def test_verify_denials(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, valid_days=1)
    key = str(created["api_key"])
    assert api_keys.verify_key(kconn, "flk_not-a-real-key") == {
        "ok": False,
        "reason": "unknown_key",
        "scope": "read",
    }
    past = format_ts(parse_ts(str(created["created_at"])) - timedelta(seconds=1))
    assert api_keys.verify_key(kconn, key, at=past)["reason"] == "not_yet_valid"
    after_expiry = format_ts(parse_ts(str(created["expires_at"])) + timedelta(seconds=1))
    assert api_keys.verify_key(kconn, key, at=after_expiry)["reason"] == "expired"
    # The expiry moment itself is out.
    assert api_keys.verify_key(kconn, key, at=str(created["expires_at"]))["reason"] == "expired"
    with pytest.raises(ValidationError, match="scope must be one of"):
        api_keys.verify_key(kconn, key, scope="everything")
    with pytest.raises(ValidationError, match="non-empty"):
        api_keys.verify_key(kconn, "   ")
    with pytest.raises(ValidationError, match="at most 256"):
        api_keys.verify_key(kconn, "flk_" + "x" * 300)
    with pytest.raises(ValidationError, match="at must be a UTC ISO"):
        api_keys.verify_key(kconn, key, at="")  # type: ignore[arg-type]


def test_revoke_is_terminal_and_idempotent(kconn: sqlite3.Connection) -> None:
    created = issue(kconn)
    key_id = int(created["id"])  # type: ignore[arg-type]
    revoked = api_keys.revoke_key(kconn, key_id, reason="vendor rotated", actor="ops")
    assert revoked["status"] == "revoked"
    assert revoked["revoked_by"] == "ops"
    assert revoked["revoke_reason"] == "vendor rotated"
    again = api_keys.revoke_key(kconn, key_id, reason="second time")
    assert again["revoked_at"] == revoked["revoked_at"]  # first stamp stands
    assert again["revoke_reason"] == "vendor rotated"
    result = api_keys.verify_key(kconn, str(created["api_key"]))
    assert result["ok"] is False and result["reason"] == "revoked"
    audit = kconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'api_key' ORDER BY id"
    ).fetchall()
    assert [entry["action"] for entry in audit] == ["api_key.created", "api_key.revoked"]
    with pytest.raises(NotFoundError, match="api key"):
        api_keys.revoke_key(kconn, 999)
    with pytest.raises(ValidationError, match="positive whole number"):
        api_keys.get_key(kconn, True)  # type: ignore[arg-type]


def test_key_lookalikes_are_scrubbed_from_free_text(
    kconn: sqlite3.Connection,
) -> None:
    created = issue(kconn, "sync flk_abcdefgh12345678")
    assert created["name"] == "sync flk_***"
    revoked = api_keys.revoke_key(
        kconn,
        int(created["id"]),  # type: ignore[arg-type]
        reason=f"leaked {created['api_key']}",
    )
    assert revoked["revoke_reason"] == "leaked flk_***"
    assert str(created["api_key"]) not in str(revoked)


def test_list_and_expiring(kconn: sqlite3.Connection) -> None:
    soon = issue(kconn, "soon", valid_days=5)
    later = issue(kconn, "later", valid_days=90)
    issue(kconn, "forever")
    gone = issue(kconn, "gone", valid_days=1)
    api_keys.revoke_key(kconn, int(gone["id"]))  # type: ignore[arg-type]
    listed = api_keys.list_keys(kconn)
    assert [entry["name"] for entry in listed] == ["gone", "forever", "later", "soon"]
    active = api_keys.list_keys(kconn, status="active")
    assert [entry["name"] for entry in active] == ["forever", "later", "soon"]
    report = api_keys.expiring_keys(kconn, within_days=30)
    assert report["expiring_count"] == 1
    assert report["expired_count"] == 0
    assert [entry["name"] for entry in report["keys"]] == ["soon"]  # type: ignore[index]
    # Judged after its expiry, the same key is the expired chase item;
    # the revoked key never appears however far ahead we look.
    future = format_ts(parse_ts(now_ts()) + timedelta(days=10))
    report = api_keys.expiring_keys(kconn, within_days=0, at=future)
    assert report["expired_count"] == 1
    assert [entry["id"] for entry in report["keys"]] == [soon["id"]]  # type: ignore[index]
    assert later["id"] not in [entry["id"] for entry in report["keys"]]  # type: ignore[index]
    with pytest.raises(ValidationError, match="within_days must be between"):
        api_keys.expiring_keys(kconn, within_days=-1)
