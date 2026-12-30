"""CLI tests for the portal statement-pack commands.

The ``portal`` group is shared with the SLA bundle commands, so
these tests also prove ``portal export`` / ``portal verify`` still
register alongside the pack leaves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.portal_schema import apply_portal_schema
from helpers import seed_customer
from test_billing_extras import seed_invoice


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_portal_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    seed_invoice(
        conn,
        customer_id,
        "INV-2026-0001",
        total_cents=8000,
        issued_at="2026-01-05T09:00:00Z",
        due_at="2026-02-04",
        lines=[("Storage January", 8000)],
    )
    conn.close()
    return str(path)


def test_portal_pack_flow_via_cli(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "pack-acme"
    pack = run_json(db_path, capsys, "portal", "pack", "ACME", str(out), "--month", "2026-01")
    assert pack["number"] == "PACK-2026-0001"
    assert pack["regenerated"] is False
    assert pack["closing_balance_cents"] == 8000
    assert (out / "statement.json").is_file()

    verified = run_json(db_path, capsys, "portal", "verify-pack", str(out))
    assert verified["ok"] is True
    assert verified["customer_code"] == "ACME"

    again = run_json(db_path, capsys, "portal", "pack", "ACME", str(out), "--month", "2026-01")
    assert again["number"] == "PACK-2026-0001"
    assert again["regenerated"] is True

    summary = run_json(db_path, capsys, "portal", "summary", "ACME", "--month", "2026-01")
    assert summary["net_owed_cents"] == 8000
    assert summary["latest_pack"]["number"] == "PACK-2026-0001"

    packs = run_json(db_path, capsys, "portal", "packs", "--customer", "ACME")
    assert [row["number"] for row in packs] == ["PACK-2026-0001"]

    shown = run_json(db_path, capsys, "portal", "show-pack", "PACK-2026-0001")
    assert shown["customer_code"] == "ACME"
    assert shown["period_start"] == "2026-01-01"

    coverage = run_json(db_path, capsys, "portal", "coverage", "--month", "2026-01")
    assert coverage["covered_count"] == 1
    assert coverage["missing_customer_codes"] == []


def test_portal_pack_period_options(db_path: str, tmp_path: Path) -> None:
    out = tmp_path / "pack-acme"
    assert (
        run(
            db_path,
            "portal",
            "pack",
            "ACME",
            str(out),
            "--month",
            "2026-01",
            "--from",
            "2026-01-01",
        )
        != 0
    )
    assert run(db_path, "portal", "pack", "ACME", str(out), "--from", "2026-01-01") != 0
    assert run(db_path, "portal", "summary", "ACME", "--month", "2026-13") != 0
    assert (
        run(
            db_path,
            "portal",
            "pack",
            "ACME",
            str(out),
            "--from",
            "2026-01-01",
            "--to",
            "2026-01-31",
        )
        == 0
    )


def test_portal_sla_bundle_still_registered(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = tmp_path / "portal-acme"
    result = run_json(
        db_path,
        capsys,
        "portal",
        "export",
        "ACME",
        str(bundle),
        "--from",
        "2026-01-01",
        "--to",
        "2026-01-31",
    )
    assert result["customer_code"] == "ACME"
    verified = run_json(db_path, capsys, "portal", "verify", str(bundle))
    assert verified["ok"] is True


def test_portal_verify_pack_failure_exit_code(db_path: str, tmp_path: Path) -> None:
    out = tmp_path / "pack-acme"
    assert run(db_path, "portal", "pack", "ACME", str(out), "--month", "2026-01") == 0
    (out / "payments.csv").write_text("tampered\n", encoding="utf-8")
    assert run(db_path, "portal", "verify-pack", str(out)) == 1
