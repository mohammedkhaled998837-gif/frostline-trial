"""CLI tests for the ``contacts`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.contacts_schema import apply_contacts_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_contacts_schema(conn)
    conn.close()
    return str(path)


def test_contact_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "contacts",
        "create",
        "Sam Reed",
        "carrier",
        "--organisation",
        "Nile Haulage",
        "--phone",
        "+20 100 123 4567",
        "--email",
        "sam@nilehaulage.example",
        "--tag",
        "night-shift",
    )
    assert created["primary_phone"] == "+201001234567"
    assert created["tags"] == ["night-shift"]

    run_json(
        db_path,
        capsys,
        "contacts",
        "create",
        "Mona Adel",
        "customer",
        "--email",
        "mona@delta.example",
    )
    listed = run_json(db_path, capsys, "contacts", "list", "--kind", "carrier")
    assert [entry["name"] for entry in listed] == ["Sam Reed"]
    found = run_json(db_path, capsys, "contacts", "search", "4567")
    assert [entry["name"] for entry in found] == ["Sam Reed"]

    shown = run_json(db_path, capsys, "contacts", "show", "Sam Reed", "carrier")
    assert shown["organisation"] == "Nile Haulage"

    updated = run_json(
        db_path,
        capsys,
        "contacts",
        "update",
        "Sam Reed",
        "carrier",
        "--phone",
        "+201009999999",
        "--clear-tags",
    )
    assert updated["changed"] == ["phones", "tags"]
    assert updated["phones"] == ["+201009999999"]
    assert updated["emails"] == ["sam@nilehaulage.example"]

    archived = run_json(db_path, capsys, "contacts", "archive", "Sam Reed", "carrier")
    assert archived["status"] == "archived"
    assert run_json(db_path, capsys, "contacts", "search", "reed") == []
    archived_list = run_json(db_path, capsys, "contacts", "list", "--archived")
    assert [entry["name"] for entry in archived_list] == ["Sam Reed"]
    back = run_json(db_path, capsys, "contacts", "reactivate", "Sam Reed", "carrier")
    assert back["status"] == "active"


def test_create_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "contacts", "create", "Sam Reed", "carrier")
    assert code != 0
    assert "at least one email or phone" in err
    run_json(
        db_path, capsys, "contacts", "create", "Sam Reed", "carrier", "--phone", "+201001234567"
    )
    code, _out, err = run_captured(
        db_path,
        capsys,
        "contacts",
        "create",
        "sam reed",
        "carrier",
        "--phone",
        "+201009999999",
    )
    assert code != 0
    assert "already exists" in err
    code, _out, err = run_captured(db_path, capsys, "contacts", "show", "Nobody", "other")
    assert code != 0
    assert "other contact not found" in err
