"""Review round 61: opt-in authorization enforcement at CLI dispatch.

Session and API-key verification existed, but no mutating command
consulted either, so the admin/operator/viewer hierarchy governed
nothing. With ``FROSTLINE_REQUIRE_AUTH=1`` the dispatcher now
requires a valid session token (``FROSTLINE_SESSION``) or API key
(``FROSTLINE_API_KEY``): viewers read, operators mutate, and only
admins manage operators and API keys. Unset, local use is unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured
from frostline import api_keys, sessions
from frostline import db as db_module

PASSWORD = "correct horse battery"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def _token(db_path: str, username: str, role: str) -> str:
    conn = db_module.connect(db_path)
    try:
        sessions.create_operator(conn, username, PASSWORD, role=role, actor="setup")
        granted = sessions.login(conn, username, PASSWORD, valid_hours=8)
    finally:
        conn.close()
    assert granted["ok"] is True
    return str(granted["session_token"])


def _chamber_add(db_path: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    return run_captured(
        db_path,
        capsys,
        "chamber",
        "add",
        "FZ-01",
        "--name",
        "Freezer 1",
        "--kind",
        "freezer",
        "--min-temp",
        "-25",
        "--max-temp",
        "-18",
        "--target-temp",
        "-21",
        "--severity-minor-limit",
        "2",
        "--severity-major-limit",
        "5",
        "--severity-sustained-minutes",
        "240",
    )


def test_disabled_by_default_local_use_unchanged(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FROSTLINE_REQUIRE_AUTH", raising=False)
    monkeypatch.delenv("FROSTLINE_SESSION", raising=False)
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 0, err


def test_enabled_without_credential_refuses_mutation_and_read(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.delenv("FROSTLINE_SESSION", raising=False)
    monkeypatch.delenv("FROSTLINE_API_KEY", raising=False)
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 9
    assert "authorization" in err
    code, _out, err = run_captured(db_path, capsys, "chamber", "list")
    assert code == 9
    assert "authorization" in err


def test_viewer_reads_but_cannot_mutate(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _token(db_path, "vera.viewer", "viewer")
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.setenv("FROSTLINE_SESSION", token)
    code, _out, err = run_captured(db_path, capsys, "chamber", "list")
    assert code == 0, err
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 9
    assert "operator" in err


def test_operator_mutates_but_cannot_manage_operators_or_keys(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _token(db_path, "oliver.operator", "operator")
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.setenv("FROSTLINE_SESSION", token)
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 0, err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "operators",
        "create",
        "mallory",
        "--password",
        PASSWORD,
        "--role",
        "admin",
    )
    assert code == 9
    assert "admin" in err
    code, _out, err = run_captured(
        db_path, capsys, "api-keys", "create", "sync", "--scope", "write"
    )
    assert code == 9
    assert "admin" in err


def test_admin_manages_operators(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _token(db_path, "ada.admin", "admin")
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.setenv("FROSTLINE_SESSION", token)
    code, _out, err = run_captured(
        db_path,
        capsys,
        "operators",
        "create",
        "sam.reed",
        "--password",
        PASSWORD,
        "--role",
        "operator",
    )
    assert code == 0, err


def test_invalid_and_expired_credentials_refused(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.setenv("FROSTLINE_SESSION", "fls_not-a-real-token")
    code, _out, err = run_captured(db_path, capsys, "chamber", "list")
    assert code == 9
    assert "unknown_session" in err

    conn = db_module.connect(db_path)
    try:
        sessions.create_operator(conn, "erin.expired", PASSWORD, role="operator", actor="setup")
        granted = sessions.login(conn, "erin.expired", PASSWORD, valid_hours=1)
        assert granted["ok"] is True
        conn.execute(
            "UPDATE operator_sessions SET created_at = '2020-01-01T00:00:00Z', "
            "expires_at = '2020-01-01T01:00:00Z', last_seen_at = '2020-01-01T00:00:00Z' "
            "WHERE id = ?",
            (granted["session_id"],),
        )
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv("FROSTLINE_SESSION", str(granted["session_token"]))
    code, _out, err = run_captured(db_path, capsys, "chamber", "list")
    assert code == 9
    assert "expired" in err


def test_api_key_scopes_govern_like_roles(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = db_module.connect(db_path)
    try:
        read_key = api_keys.create_key(conn, "reader", scopes=("read",), actor="setup")
        write_key = api_keys.create_key(conn, "writer", scopes=("write",), actor="setup")
    finally:
        conn.close()
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.delenv("FROSTLINE_SESSION", raising=False)
    monkeypatch.setenv("FROSTLINE_API_KEY", str(read_key["api_key"]))
    code, _out, err = run_captured(db_path, capsys, "chamber", "list")
    assert code == 0, err
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 9
    monkeypatch.setenv("FROSTLINE_API_KEY", str(write_key["api_key"]))
    code, _out, err = _chamber_add(db_path, capsys)
    assert code == 0, err


def test_login_stays_reachable_when_enabled(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = db_module.connect(db_path)
    try:
        sessions.create_operator(conn, "sam.reed", PASSWORD, role="operator", actor="setup")
    finally:
        conn.close()
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.delenv("FROSTLINE_SESSION", raising=False)
    monkeypatch.delenv("FROSTLINE_API_KEY", raising=False)
    code, out, err = run_captured(
        db_path,
        capsys,
        "operators",
        "login",
        "sam.reed",
        "--password",
        PASSWORD,
        "--valid-hours",
        "8",
        "--json",
    )
    assert code == 0, err
    assert '"ok": true' in out
