"""CLI tests for the ``portal token`` subgroup."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.portal_tokens_schema import apply_portal_tokens_schema
from helpers import seed_customer


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_portal_tokens_schema(conn)
    seed_customer(conn, "ACME")
    conn.close()
    return str(path)


def test_token_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "portal",
        "token",
        "create",
        "ACME",
        "--label",
        "AP system",
        "--scope",
        "statements",
        "--scope",
        "invoices",
        "--valid-days",
        "90",
        "--daily-limit",
        "5",
    )
    token = created["token"]
    assert token.startswith("flp_")
    assert created["scopes"] == ["invoices", "statements"]
    token_id = str(created["id"])

    listed = run_json(db_path, capsys, "portal", "token", "list", "--customer", "ACME")
    assert [entry["id"] for entry in listed] == [created["id"]]
    assert "token" not in listed[0]

    shown = run_json(db_path, capsys, "portal", "token", "show", token_id)
    assert shown["label"] == "AP system"

    granted = run_json(
        db_path,
        capsys,
        "portal",
        "token",
        "verify",
        token,
        "--scope",
        "statements",
        "--resource",
        "PACK-2026-0001",
    )
    assert granted["ok"] is True
    assert granted["remaining_today"] == 4

    code, out, _err = run_captured(
        db_path,
        capsys,
        "portal",
        "token",
        "verify",
        token,
        "--scope",
        "sla",
        "--json",
    )
    assert code == 1  # denied verification is a failing exit for scripts
    assert '"scope_not_granted"' in out

    usage = run_json(db_path, capsys, "portal", "token", "usage", "--customer", "ACME")
    assert usage["total_used"] == 1

    log = run_json(db_path, capsys, "portal", "token", "log", "--outcome", "denied")
    assert [entry["reason"] for entry in log] == ["scope_not_granted"]

    expiring = run_json(db_path, capsys, "portal", "token", "expiring", "--within-days", "120")
    assert expiring["expiring_count"] == 1

    revoked = run_json(
        db_path,
        capsys,
        "portal",
        "token",
        "revoke",
        token_id,
        "--reason",
        "staff change",
    )
    assert revoked["status"] == "revoked"
    code, out, _err = run_captured(
        db_path,
        capsys,
        "portal",
        "token",
        "verify",
        token,
        "--scope",
        "statements",
        "--json",
    )
    assert code == 1
    assert '"revoked"' in out


def test_portal_group_still_has_pack_commands(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # The token subgroup shares the portal group with statement packs;
    # registering it must not shadow the existing leaves.
    packs = run_json(db_path, capsys, "portal", "packs")
    assert packs == []
    code, out, _err = run_captured(db_path, capsys, "portal", "token", "list")
    assert code == 0
    assert "customer_code" in out
