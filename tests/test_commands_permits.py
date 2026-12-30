"""CLI tests for the permits command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import chambers, sites
from frostline import db as db_module
from frostline.permits_schema import apply_permits_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_permits_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-24_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    conn.close()
    return str(path)


def test_permit_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    permit = run_json(
        db_path,
        capsys,
        "permits",
        "create",
        "--type",
        "hot_work",
        "--chamber",
        "FZ-01",
        "--work",
        "Weld evaporator bracket",
        "--issuer",
        "jo",
        "--acceptor",
        "sam",
        "--from",
        "2026-01-05T08:00:00Z",
        "--until",
        "2026-01-05T16:00:00Z",
    )
    number = permit["number"]
    assert permit["status"] == "draft"

    run_json(db_path, capsys, "permits", "hazard", "add", number, "Sparks", "--risk", "high")
    with_control = run_json(
        db_path, capsys, "permits", "control", "add", number, "Fire watch posted"
    )
    control_id = str(with_control["controls"][0]["id"])
    run_json(
        db_path,
        capsys,
        "permits",
        "control",
        "confirm",
        number,
        control_id,
        "--by",
        "jo",
        "--at",
        "2026-01-05T08:00:00Z",
    )
    with_isolation = run_json(
        db_path,
        capsys,
        "permits",
        "isolation",
        "add",
        number,
        "Evaporator fan breaker",
        "--lock",
        "L-44",
    )
    isolation_id = str(with_isolation["isolations"][0]["id"])

    issued = run_json(db_path, capsys, "permits", "issue", number, "--at", "2026-01-05T08:00:00Z")
    assert issued["status"] == "issued"
    run_json(
        db_path,
        capsys,
        "permits",
        "isolation",
        "apply",
        number,
        isolation_id,
        "--by",
        "sam",
        "--at",
        "2026-01-05T08:00:00Z",
    )
    accepted = run_json(
        db_path, capsys, "permits", "accept", number, "--at", "2026-01-05T08:30:00Z"
    )
    assert accepted["status"] == "active"

    board = run_json(
        db_path, capsys, "permits", "report", "board", "--as-of", "2026-01-05T12:00:00Z"
    )
    assert board["live_count"] == 1

    closed = run_json(
        db_path,
        capsys,
        "permits",
        "close",
        number,
        "--handback",
        "Area clear, fan running",
        "--restore-isolations",
        "--at",
        "2026-01-05T15:00:00Z",
    )
    assert closed["status"] == "closed"
    assert closed["isolations"][0]["restored_by"] == "sam"

    shown = run_json(db_path, capsys, "permits", "show", number)
    assert [event["kind"] for event in shown["events"]] == [
        "created",
        "issued",
        "accepted",
        "closed",
    ]


def test_permit_conflict_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    def ready() -> str:
        permit = run_json(
            db_path,
            capsys,
            "permits",
            "create",
            "--type",
            "electrical",
            "--chamber",
            "FZ-01",
            "--work",
            "Replace fan motor",
            "--issuer",
            "jo",
            "--acceptor",
            "sam",
            "--from",
            "2026-01-05T08:00:00Z",
            "--until",
            "2026-01-05T16:00:00Z",
        )
        number = str(permit["number"])
        run_json(db_path, capsys, "permits", "hazard", "add", number, "Live conductors")
        with_control = run_json(db_path, capsys, "permits", "control", "add", number, "Prove dead")
        run_json(
            db_path,
            capsys,
            "permits",
            "control",
            "confirm",
            number,
            str(with_control["controls"][0]["id"]),
            "--by",
            "jo",
            "--at",
            "2026-01-05T08:00:00Z",
        )
        return number

    first = ready()
    run_json(db_path, capsys, "permits", "issue", first, "--at", "2026-01-05T08:00:00Z")
    second = ready()
    code, _out, err = run_captured(
        db_path, capsys, "permits", "issue", second, "--at", "2026-01-05T08:00:00Z"
    )
    assert code != 0
    assert "already covers this chamber" in err
