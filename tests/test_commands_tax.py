"""CLI tests for the tax command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.tax_schema import apply_tax_schema
from test_tax import make_card, seed_activity


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_tax_schema(conn)
    seed_activity(conn)
    make_card(conn)
    conn.close()
    return str(path)


def test_tax_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    jurisdiction = run_json(
        db_path, capsys, "tax", "jurisdiction", "add", "CA-ON", "Ontario, Canada"
    )
    assert jurisdiction["code"] == "CA-ON"  # type: ignore[index]
    rule = run_json(
        db_path,
        capsys,
        "tax",
        "rule",
        "add",
        "CA-ON",
        "all",
        "1300",
        "--valid-from",
        "2026-01-01",
    )
    assert rule["rate_bps"] == 1300  # type: ignore[index]
    run_json(
        db_path,
        capsys,
        "tax",
        "rule",
        "add",
        "CA-ON",
        "storage",
        "0",
        "--valid-from",
        "2026-01-01",
    )
    rules = run_json(db_path, capsys, "tax", "rule", "list", "--jurisdiction", "CA-ON")
    assert len(rules) == 2  # type: ignore[arg-type]
    profile = run_json(db_path, capsys, "tax", "profile", "set", "ACME", "CA-ON")
    assert profile["exempt"] is False  # type: ignore[index]
    shown = run_json(db_path, capsys, "tax", "profile", "show", "ACME")
    assert shown["jurisdiction_code"] == "CA-ON"  # type: ignore[index]
    profiles = run_json(db_path, capsys, "tax", "profile", "list")
    assert len(profiles) == 1  # type: ignore[arg-type]

    # Billing preview through the CLI taxes receiving at 13% and
    # storage at 0% under the profile.
    preview = run_json(
        db_path,
        capsys,
        "invoice",
        "preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-10",
    )
    assert preview["tax_cents"] == 650  # type: ignore[index]
    assert preview["tax_jurisdiction_code"] == "CA-ON"  # type: ignore[index]

    cleared = run_json(db_path, capsys, "tax", "profile", "clear", "ACME")
    assert cleared["cleared"] is True  # type: ignore[index]
    shown = run_json(db_path, capsys, "tax", "profile", "show", "ACME")
    assert shown["profile"] is None  # type: ignore[index]


def test_tax_exempt_profile_and_report_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(db_path, capsys, "tax", "jurisdiction", "add", "CA-ON", "Ontario")
    profile = run_json(
        db_path,
        capsys,
        "tax",
        "profile",
        "set",
        "ACME",
        "CA-ON",
        "--exempt",
        "--certificate",
        "EX-441",
        "--expires",
        "2027-06-30",
    )
    assert profile["exempt"] is True  # type: ignore[index]
    report = run_json(db_path, capsys, "tax", "report", "2026-01-01", "2026-01-31")
    assert report["total_tax_cents"] == 0  # type: ignore[index]
    assert report["rows"] == []  # type: ignore[index]
    # Exempt without a certificate is a clean typed failure.
    assert (
        run(
            db_path,
            "tax",
            "profile",
            "set",
            "ACME",
            "CA-ON",
            "--exempt",
        )
        != 0
    )
    capsys.readouterr()
