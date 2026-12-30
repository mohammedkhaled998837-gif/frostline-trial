"""CLI tests for the ``views`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.views_schema import apply_views_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_views_schema(conn)
    conn.close()
    return str(path)


def test_view_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "views",
        "create",
        "Expiring soon",
        "lots",
        "--filter",
        '{"status": "available", "days": 7}',
        "--owner",
        "sam.reed",
        "--default",
    )
    assert created["filter"] == {"days": 7, "status": "available"}
    assert created["is_default"] is True

    run_json(
        db_path,
        capsys,
        "views",
        "create",
        "Open claims",
        "claims",
        "--filter",
        '{"status": "open"}',
        "--owner",
        "mona",
        "--shared",
    )
    listed = run_json(db_path, capsys, "views", "list", "--owner", "sam.reed")
    assert [entry["name"] for entry in listed] == ["Open claims", "Expiring soon"]

    shown = run_json(
        db_path, capsys, "views", "show", "Expiring soon", "lots", "--owner", "sam.reed"
    )
    assert shown["owner"] == "sam.reed"

    updated = run_json(
        db_path,
        capsys,
        "views",
        "update",
        "Expiring soon",
        "lots",
        "--owner",
        "sam.reed",
        "--filter",
        '{"days": 3}',
        "--shared",
    )
    assert updated["changed"] == ["filter", "shared"]

    default = run_json(db_path, capsys, "views", "default", "lots", "--owner", "sam.reed")
    assert default["name"] == "Expiring soon"
    no_default = run_json(db_path, capsys, "views", "default", "claims", "--owner", "sam.reed")
    assert no_default == {}

    moved = run_json(
        db_path,
        capsys,
        "views",
        "set-default",
        "Open claims",
        "claims",
        "--owner",
        "mona",
    )
    assert moved["is_default"] is True

    deleted = run_json(
        db_path, capsys, "views", "delete", "Expiring soon", "lots", "--owner", "sam.reed"
    )
    assert deleted["deleted"] is True
    remaining = run_json(db_path, capsys, "views", "list")
    assert [entry["name"] for entry in remaining] == ["Open claims"]


def test_view_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_captured(
        db_path,
        capsys,
        "views",
        "create",
        "Bad filter",
        "lots",
        "--filter",
        '{"status": {"nested": true}}',
    )
    assert code == 2
    assert "filter" in err

    run_json(db_path, capsys, "views", "create", "Mine", "lots", "--owner", "sam.reed")
    code, _, err = run_captured(
        db_path, capsys, "views", "create", "mine", "lots", "--owner", "sam.reed"
    )
    assert code == 4
    assert "already has a lots view" in err

    code, _, err = run_captured(
        db_path, capsys, "views", "show", "Missing", "lots", "--owner", "sam.reed"
    )
    assert code == 3
    assert "not found" in err
