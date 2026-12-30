"""CLI tests for the ``api-keys`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.api_keys_schema import apply_api_keys_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_api_keys_schema(conn)
    conn.close()
    return str(path)


def test_key_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "api-keys",
        "create",
        "wms-sync",
        "--scope",
        "write",
        "--scope",
        "read",
        "--valid-days",
        "180",
    )
    key = created["api_key"]
    assert key.startswith("flk_")
    assert created["scopes"] == ["read", "write"]
    key_id = str(created["id"])

    listed = run_json(db_path, capsys, "api-keys", "list")
    assert [entry["id"] for entry in listed] == [created["id"]]
    assert "api_key" not in listed[0]

    shown = run_json(db_path, capsys, "api-keys", "show", key_id)
    assert shown["name"] == "wms-sync"

    granted = run_json(db_path, capsys, "api-keys", "verify", key, "--scope", "write")
    assert granted["ok"] is True
    assert granted["usage_count"] == 1

    code, out, _err = run_captured(
        db_path, capsys, "api-keys", "verify", key, "--scope", "admin", "--json"
    )
    assert code == 1  # denied verification is a failing exit for scripts
    assert '"scope_not_granted"' in out

    expiring = run_json(db_path, capsys, "api-keys", "expiring", "--within-days", "365")
    assert expiring["expiring_count"] == 1

    revoked = run_json(db_path, capsys, "api-keys", "revoke", key_id, "--reason", "rotated")
    assert revoked["status"] == "revoked"
    code, out, _err = run_captured(db_path, capsys, "api-keys", "verify", key, "--json")
    assert code == 1
    assert '"revoked"' in out


def test_create_defaults_to_read_scope_and_human_output(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(db_path, capsys, "api-keys", "create", "nightly-reports")
    assert created["scopes"] == ["read"]
    assert created["expires_at"] == ""
    code, out, _err = run_captured(db_path, capsys, "api-keys", "list", "--status", "active")
    assert code == 0
    assert "nightly-reports" in out
    # A duplicate name is a typed conflict, not a crash.
    code, _out, err = run_captured(db_path, capsys, "api-keys", "create", "NIGHTLY-REPORTS")
    assert code != 0
    assert "already exists" in err
