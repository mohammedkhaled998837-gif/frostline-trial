"""CLI tests for the documents command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import labour, sites
from frostline.documents_schema import apply_documents_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_documents_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    labour.create_worker(conn, code="W-101", name="Ana Ruiz", role="picker")
    conn.close()
    return str(path)


def test_document_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    policy = run_json(
        db_path,
        capsys,
        "documents",
        "policy",
        "set",
        "PROCEDURE",
        "--years",
        "1",
        "--action",
        "destroy",
    )
    assert policy["retention_years"] == 1
    assert policy["disposition_action"] == "destroy"
    policies = run_json(db_path, capsys, "documents", "policy", "list")
    assert [row["category"] for row in policies] == ["PROCEDURE"]

    created = run_json(
        db_path,
        capsys,
        "documents",
        "create",
        "Chamber defrost procedure",
        "--category",
        "PROCEDURE",
        "--owner",
        "qa.lead",
        "--site",
        "NORTH",
        "--review-months",
        "6",
    )
    number = created["number"]
    assert created["status"] == "draft"
    run_json(db_path, capsys, "documents", "submit", number)
    approved = run_json(
        db_path,
        capsys,
        "documents",
        "approve",
        number,
        "--by",
        "ops.manager",
        "--effective",
        "2026-01-15",
    )
    assert approved["review_due_date"] == "2026-07-15"

    required = run_json(db_path, capsys, "documents", "ack-require", number, "W-101")
    assert required["created"] == 1
    acked = run_json(db_path, capsys, "documents", "ack", number, "W-101")
    assert acked["worker_code"] == "W-101"
    acks = run_json(db_path, capsys, "documents", "report", "acknowledgements")
    assert acks["compliance_bp"] == 10000

    shown = run_json(db_path, capsys, "documents", "show", number)
    assert shown["versions"][0]["version_no"] == 1
    listed = run_json(db_path, capsys, "documents", "list", "--status", "approved")
    assert [row["number"] for row in listed] == [number]

    obsolete = run_json(
        db_path,
        capsys,
        "documents",
        "obsolete",
        number,
        "--reason",
        "Superseded",
        "--on",
        "2024-06-01",
    )
    assert obsolete["disposition_due_date"] == "2025-06-01"
    disposition = run_json(
        db_path, capsys, "documents", "report", "disposition", "--as-of", "2025-06-02"
    )
    assert disposition["due_count"] == 1
    disposed = run_json(
        db_path,
        capsys,
        "documents",
        "dispose",
        number,
        "--method",
        "destroy",
        "--by",
        "qa.lead",
        "--on",
        "2025-06-02",
    )
    assert disposed["disposed_date"] == "2025-06-02"
    summary = run_json(db_path, capsys, "documents", "report", "summary")
    assert summary["disposed"] == 1


def test_document_errors_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "documents",
        "create",
        "PPE rules",
        "--category",
        "POLICY",
        "--owner",
        "qa.lead",
    )
    code, _out, err = run_captured(
        db_path, capsys, "documents", "approve", created["number"], "--by", "ops"
    )
    assert code != 0
    assert "in_review" in err
    code, _out, err = run_captured(db_path, capsys, "documents", "show", "DOC-2026-9999")
    assert code != 0
    assert "not found" in err
