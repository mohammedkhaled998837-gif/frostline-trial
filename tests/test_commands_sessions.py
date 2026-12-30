"""CLI tests for the ``operators`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.sessions_schema import apply_sessions_schema

PASSWORD = "correct horse battery"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_sessions_schema(conn)
    conn.close()
    return str(path)


def test_operator_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "operators",
        "create",
        "sam.reed",
        "--password",
        PASSWORD,
        "--role",
        "admin",
        "--display-name",
        "Sam Reed",
    )
    assert created["username"] == "sam.reed"
    assert created["role"] == "admin"
    assert "password_hash" not in created

    listed = run_json(db_path, capsys, "operators", "list")
    assert [entry["username"] for entry in listed] == ["sam.reed"]

    code, out, _err = run_captured(
        db_path,
        capsys,
        "operators",
        "login",
        "sam.reed",
        "--password",
        "wrong password!",
        "--valid-hours",
        "8",
        "--json",
    )
    assert code == 1  # denied login is a failing exit for scripts
    assert '"bad_password"' in out

    granted = run_json(
        db_path,
        capsys,
        "operators",
        "login",
        "sam.reed",
        "--password",
        PASSWORD,
        "--valid-hours",
        "8",
    )
    assert granted["ok"] is True
    token = granted["session_token"]
    assert token.startswith("fls_")

    verified = run_json(db_path, capsys, "operators", "verify-session", token, "--role", "admin")
    assert verified["ok"] is True

    history = run_json(db_path, capsys, "operators", "history", "--username", "sam.reed")
    assert [entry["outcome"] for entry in history] == ["success", "denied"]

    logged_out = run_json(db_path, capsys, "operators", "logout", token)
    assert logged_out["ok"] is True
    code, out, _err = run_captured(db_path, capsys, "operators", "verify-session", token, "--json")
    assert code == 1
    assert '"revoked"' in out


def test_operator_admin_actions_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(
        db_path,
        capsys,
        "operators",
        "create",
        "vic.viewer",
        "--password",
        PASSWORD,
        "--role",
        "viewer",
    )
    shown = run_json(db_path, capsys, "operators", "show", "vic.viewer")
    assert shown["role"] == "viewer"

    promoted = run_json(db_path, capsys, "operators", "set-role", "vic.viewer", "operator")
    assert promoted["role"] == "operator"

    granted = run_json(
        db_path,
        capsys,
        "operators",
        "login",
        "vic.viewer",
        "--password",
        PASSWORD,
        "--valid-hours",
        "8",
    )
    sessions_list = run_json(db_path, capsys, "operators", "sessions", "--username", "vic.viewer")
    assert [entry["id"] for entry in sessions_list] == [granted["session_id"]]

    revoked = run_json(
        db_path,
        capsys,
        "operators",
        "revoke-session",
        str(granted["session_id"]),
        "--reason",
        "lost laptop",
    )
    assert revoked["status"] == "revoked"

    disabled = run_json(db_path, capsys, "operators", "disable", "vic.viewer")
    assert disabled["status"] == "disabled"
    code, out, _err = run_captured(
        db_path,
        capsys,
        "operators",
        "login",
        "vic.viewer",
        "--password",
        PASSWORD,
        "--valid-hours",
        "8",
        "--json",
    )
    assert code == 1
    assert '"disabled"' in out

    run_json(db_path, capsys, "operators", "enable", "vic.viewer")
    run_json(
        db_path,
        capsys,
        "operators",
        "reset-password",
        "vic.viewer",
        "--password",
        "reset by admin!",
    )
    assert (
        run_json(
            db_path,
            capsys,
            "operators",
            "login",
            "vic.viewer",
            "--password",
            "reset by admin!",
            "--valid-hours",
            "8",
        )["ok"]
        is True
    )
