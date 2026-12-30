"""CLI tests for the onboarding command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import catalog
from frostline import db as db_module
from frostline.onboarding_schema import apply_onboarding_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_onboarding_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    conn.close()
    return str(path)


def test_onboarding_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    template = run_json(
        db_path,
        capsys,
        "onboarding",
        "template",
        "add",
        "STANDARD",
        "Standard customer",
        "--item",
        "TRADE-LICENCE:licence:required:expiry",
        "--item",
        "INSURANCE:insurance:required:expiry",
        "--item",
        "TAX-ID:tax_id:required",
        "--item",
        "REFERENCES:other:optional",
    )
    assert len(template["items"]) == 4  # type: ignore[index]
    case = run_json(db_path, capsys, "onboarding", "case", "open", "ACME", "STANDARD")
    number = case["number"]  # type: ignore[index]
    assert case["required_total"] == 3  # type: ignore[index]
    for item, expires in (
        ("TRADE-LICENCE", "2028-01-01"),
        ("INSURANCE", "2027-06-01"),
    ):
        run_json(
            db_path,
            capsys,
            "onboarding",
            "case",
            "record",
            number,
            item,
            "--reference",
            f"REF-{item}",
            "--expires",
            expires,
        )
        run_json(
            db_path, capsys, "onboarding", "case", "verify", number, item, "--on", "2026-12-26"
        )
    run_json(
        db_path, capsys, "onboarding", "case", "record", number, "TAX-ID", "--reference", "T-1"
    )
    run_json(
        db_path, capsys, "onboarding", "case", "verify", number, "TAX-ID", "--on", "2026-12-26"
    )
    run_json(db_path, capsys, "onboarding", "case", "risk", number, "low")
    run_json(db_path, capsys, "onboarding", "case", "submit", number)
    approved = run_json(
        db_path, capsys, "onboarding", "case", "approve", number, "--on", "2026-12-26"
    )
    assert approved["status"] == "approved"  # type: ignore[index]
    assert approved["next_review_at"] == "2027-06-01"  # type: ignore[index]

    flag = run_json(db_path, capsys, "onboarding", "check", "ACME", "--as-of", "2026-12-26")
    assert flag["blocked"] is False  # type: ignore[index]
    report = run_json(
        db_path, capsys, "onboarding", "report", "compliance", "--as-of", "2026-12-26"
    )
    assert report["blocked_count"] == 0  # type: ignore[index]
    expiry = run_json(
        db_path,
        capsys,
        "onboarding",
        "report",
        "expiry",
        "--as-of",
        "2027-05-20",
        "--within-days",
        "30",
    )
    assert expiry["expiring_count"] == 1  # type: ignore[index]
    reviews = run_json(db_path, capsys, "onboarding", "report", "reviews", "--as-of", "2027-06-02")
    assert reviews["overdue_count"] == 1  # type: ignore[index]


def test_onboarding_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "onboarding",
        "template",
        "add",
        "BAD",
        "Bad",
        "--item",
        "THING:other:bogus",
    )
    assert code != 0
    assert "unknown flag" in err
    code, _out, err = run_captured(db_path, capsys, "onboarding", "check", "NOPE")
    assert code != 0
    assert "not found" in err
    code, _out, _err = run_captured(db_path, capsys, "onboarding", "template", "list")
    assert code == 0
