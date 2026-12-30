"""CLI tests for the visitors command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import sites
from frostline.visitors_schema import apply_visitors_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_visitors_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    conn.close()
    return str(path)


def test_visitor_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    company = run_json(
        db_path,
        capsys,
        "visitors",
        "company",
        "add",
        "COOLFIX",
        "CoolFix Refrigeration",
        "--insurance-expiry",
        "2026-12-31",
    )
    assert company["status"] == "pending"
    approved = run_json(db_path, capsys, "visitors", "company", "approve", "COOLFIX")
    assert approved["status"] == "approved"

    visit = run_json(
        db_path,
        capsys,
        "visitors",
        "visit",
        "add",
        "Sam Reed",
        "--host",
        "jo",
        "--purpose",
        "Compressor service",
        "--company",
        "COOLFIX",
        "--site",
        "NORTH",
        "--from",
        "2026-01-05T08:00:00Z",
        "--until",
        "2026-01-05T16:00:00Z",
    )
    number = visit["number"]
    assert visit["status"] == "expected"

    # No induction yet: the gate refuses with a typed error.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "visitors",
        "visit",
        "check-in",
        number,
        "--badge",
        "B-12",
        "--at",
        "2026-01-05T08:05:00Z",
    )
    assert code != 0
    assert "induction" in err

    checked = run_json(
        db_path,
        capsys,
        "visitors",
        "visit",
        "check-in",
        number,
        "--badge",
        "B-12",
        "--at",
        "2026-01-05T08:05:00Z",
        "--induction",
    )
    assert checked["status"] == "checked_in"

    board = run_json(
        db_path, capsys, "visitors", "report", "on-site", "--as-of", "2026-01-05T10:05:00Z"
    )
    assert board["on_site_count"] == 1
    assert board["visits"][0]["minutes_on_site"] == 120

    out = run_json(
        db_path,
        capsys,
        "visitors",
        "visit",
        "check-out",
        number,
        "--at",
        "2026-01-05T15:00:00Z",
    )
    assert out["status"] == "checked_out"
    board = run_json(db_path, capsys, "visitors", "report", "on-site")
    assert board["on_site_count"] == 0


def test_walk_in_and_compliance_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(
        db_path,
        capsys,
        "visitors",
        "company",
        "add",
        "OLDCO",
        "Old Contractors",
        "--insurance-expiry",
        "2025-12-31",
    )
    run_json(db_path, capsys, "visitors", "company", "approve", "OLDCO")

    # Expired insurance blocks the walk-in at the gate.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "visitors",
        "walk-in",
        "Sam Reed",
        "--host",
        "jo",
        "--purpose",
        "Callout",
        "--badge",
        "B-1",
        "--company",
        "OLDCO",
        "--at",
        "2026-01-05T08:00:00Z",
        "--induction",
    )
    assert code != 0
    assert "insurance expired" in err

    report = run_json(db_path, capsys, "visitors", "report", "compliance", "--as-of", "2026-01-05")
    assert report["blocked_count"] == 1
    assert report["companies"][0]["code"] == "OLDCO"

    run_json(
        db_path,
        capsys,
        "visitors",
        "company",
        "insurance",
        "OLDCO",
        "--expiry",
        "2027-01-31",
    )
    visit = run_json(
        db_path,
        capsys,
        "visitors",
        "walk-in",
        "Sam Reed",
        "--host",
        "jo",
        "--purpose",
        "Callout",
        "--badge",
        "B-1",
        "--company",
        "OLDCO",
        "--site",
        "NORTH",
        "--at",
        "2026-01-05T08:00:00Z",
        "--induction",
    )
    assert visit["status"] == "checked_in"

    history = run_json(
        db_path,
        capsys,
        "visitors",
        "report",
        "history",
        "--from",
        "2026-01-05",
        "--to",
        "2026-01-05",
    )
    assert history["visit_count"] == 1
    assert history["counts_by_status"]["checked_in"] == 1

    listing = run_json(db_path, capsys, "visitors", "company", "list", "--status", "approved")
    assert [c["code"] for c in listing] == ["OLDCO"]
