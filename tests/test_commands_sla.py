"""CLI tests for the sla and portal command groups."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.sla_schema import apply_sla_schema
from helpers import seed_customer, seed_product


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_sla_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "SKU-1")
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
        "shipped_at, created_at) VALUES (?, 'ORD-1', 'shipped', "
        "'2026-12-11T08:00:00Z', '2026-12-12T08:00:00Z', '2026-12-10T08:00:00Z')",
        (customer_id,),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 10, 10, 10)",
        (int(cursor.lastrowid or 0), product_id),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_sla_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    level = run_json(
        db_path,
        capsys,
        "sla",
        "set",
        "ACME",
        "--lead-hours",
        "12",
        "--otif-target",
        "97.5",
        "--excursion-tolerance-minutes",
        "60",
    )
    assert isinstance(level, dict)
    assert level["otif_target_bp"] == 9750
    shown = run_json(db_path, capsys, "sla", "show", "ACME")
    assert isinstance(shown, dict) and shown["dispatch_lead_hours"] == 12
    listing = run_json(db_path, capsys, "sla", "list")
    assert isinstance(listing, list) and listing[0]["customer_code"] == "ACME"
    evaluation = run_json(
        db_path,
        capsys,
        "sla",
        "evaluate",
        "ACME",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-31",
    )
    assert isinstance(evaluation, dict)
    assert evaluation["met"] is False
    assert evaluation["orders"]["otif_bp"] == 0
    breaches = run_json(
        db_path,
        capsys,
        "sla",
        "breaches",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-31",
    )
    assert isinstance(breaches, dict) and breaches["breach_count"] == 1
    assert breaches["customers_not_configured"] == 0
    cleared = run_json(db_path, capsys, "sla", "clear", "ACME")
    assert isinstance(cleared, dict) and cleared["configured"] is False
    assert cleared["dispatch_lead_hours"] is None
    assert cleared["otif_target_bp"] is None
    assert cleared["excursion_tolerance_minutes"] is None


def test_sla_human_output(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(db_path, "sla", "evaluate", "ACME", "--from", "2026-12-01", "--to", "2026-12-31") == 0
    )
    out = capsys.readouterr().out
    assert "ACME" in out
    assert "otif" in out
    # Nothing was configured, so the summary says so instead of judging.
    assert "not_configured" in out


def test_portal_export_and_verify_via_cli(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "portal"
    result = run_json(
        db_path,
        capsys,
        "portal",
        "export",
        "ACME",
        str(out),
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-31",
    )
    assert isinstance(result, dict)
    assert (out / "manifest.json").is_file()
    verified = run_json(db_path, capsys, "portal", "verify", str(out))
    assert isinstance(verified, dict) and verified["ok"] is True
    (out / "portal.json").write_text("{}\n", encoding="utf-8")
    assert run(db_path, "portal", "verify", str(out), "--json") == 1
    capsys.readouterr()


def test_sla_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "sla", "show", "NOPE") == 3
    assert run(db_path, "sla", "set", "ACME", "--otif-target", "101") == 2
    # A first set must state all three targets; there are no defaults.
    assert run(db_path, "sla", "set", "ACME", "--otif-target", "97.5") == 2
    assert run(db_path, "sla", "set", "ACME", "--lead-hours", "12") == 2
    assert (
        run(db_path, "sla", "evaluate", "ACME", "--from", "2026-12-31", "--to", "2026-12-01") == 2
    )
    capsys.readouterr()
