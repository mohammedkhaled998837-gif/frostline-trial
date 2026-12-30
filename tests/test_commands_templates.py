"""CLI tests for the ``templates`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.templates_schema import apply_templates_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_templates_schema(conn)
    conn.close()
    return str(path)


def test_template_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "templates",
        "create",
        "excursion-alert",
        "email",
        "--subject",
        "Chamber {chamber} is warm",
        "--body",
        "Chamber {chamber} is at {temperature} C.",
    )
    assert created["version"] == 1
    assert created["placeholders"] == ["chamber", "temperature"]

    preview = run_json(
        db_path,
        capsys,
        "templates",
        "preview",
        "excursion-alert",
        "email",
        "--var",
        "chamber=FZ-01",
    )
    assert preview["missing"] == ["temperature"]
    assert preview["body"] == "Chamber FZ-01 is at <temperature> C."

    rendered = run_json(
        db_path,
        capsys,
        "templates",
        "render",
        "excursion-alert",
        "email",
        "--var",
        "chamber=FZ-01",
        "--var",
        "temperature=-8.5",
    )
    assert rendered["body"] == "Chamber FZ-01 is at -8.5 C."

    # Strict rendering fails loudly instead of sending half a message.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "templates",
        "render",
        "excursion-alert",
        "email",
        "--var",
        "chamber=FZ-01",
    )
    assert code != 0
    assert "missing variables: temperature" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "templates",
        "render",
        "excursion-alert",
        "email",
        "--var",
        "chamber",
    )
    assert code != 0
    assert "--var must look like name=value" in err

    revised = run_json(
        db_path,
        capsys,
        "templates",
        "revise",
        "excursion-alert",
        "email",
        "--body",
        "Chamber {chamber} is at {temperature} C. Call {on_call}.",
        "--note",
        "Add the on-call name",
    )
    assert revised["version"] == 2 and revised["changed"] == ["wording"]

    shown = run_json(db_path, capsys, "templates", "show", "excursion-alert", "email")
    assert [entry["version"] for entry in shown["versions"]] == [1, 2]
    versions = run_json(db_path, capsys, "templates", "versions", "excursion-alert", "email")
    assert [(entry["version"], entry["is_current"]) for entry in versions] == [
        (1, False),
        (2, True),
    ]

    rolled = run_json(db_path, capsys, "templates", "rollback", "excursion-alert", "email", "1")
    assert rolled["rolled_back"] is True and rolled["current_version"] == 1

    listed = run_json(db_path, capsys, "templates", "list", "--channel", "email")
    assert [entry["key"] for entry in listed] == ["excursion-alert"]

    archived = run_json(db_path, capsys, "templates", "archive", "excursion-alert", "email")
    assert archived["status"] == "archived"
    code, _out, err = run_captured(
        db_path,
        capsys,
        "templates",
        "render",
        "excursion-alert",
        "email",
        "--var",
        "chamber=FZ-01",
        "--var",
        "temperature=-8.5",
    )
    assert code != 0
    assert "archived" in err
    back = run_json(db_path, capsys, "templates", "reactivate", "excursion-alert", "email")
    assert back["status"] == "active"


def test_duplicate_and_human_output(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(
        db_path,
        capsys,
        "templates",
        "create",
        "quiet-note",
        "sms",
        "--body",
        "All quiet in {chamber}",
    )
    code, out, _err = run_captured(db_path, capsys, "templates", "list")
    assert code == 0
    assert "quiet-note" in out
    code, _out, err = run_captured(
        db_path,
        capsys,
        "templates",
        "create",
        "QUIET-NOTE",
        "sms",
        "--body",
        "Still quiet",
    )
    assert code != 0
    assert "already exists" in err
