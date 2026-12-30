"""CLI tests for the claims command group."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.claims_schema import apply_claims_schema
from test_claims import seed_loss


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_claims_schema(conn)
    seed_loss(conn)
    conn.close()
    return str(path)


def test_claims_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    policy = run_json(
        db_path,
        capsys,
        "claims",
        "policy",
        "add",
        "EXC-2026",
        "Northgate Insurance",
        "excursion",
        "--deductible",
        "500.00",
        "--limit",
        "10000.00",
        "--valid-from",
        "2026-01-01",
        "--valid-to",
        "2026-12-31",
    )
    assert policy["deductible_cents"] == 50_000  # type: ignore[index]
    claim = run_json(
        db_path,
        capsys,
        "claims",
        "claim",
        "create",
        "EXC-2026",
        "excursion",
        "2026-12-20T02:00:00Z",
        "2026-12-20T09:30:00Z",
        "--description",
        "compressor trip",
    )
    number = claim["number"]  # type: ignore[index]
    claim = run_json(
        db_path,
        capsys,
        "claims",
        "line",
        "add",
        number,
        "--damage-event",
        "1",
        "--qty",
        "120",
        "--unit-value",
        "18.50",
    )
    assert claim["claimed_cents"] == 222_000  # type: ignore[index]
    assert claim["net_claimed_cents"] == 172_000  # type: ignore[index]
    claim = run_json(db_path, capsys, "claims", "evidence", "add", number, "excursion", "7")
    assert claim["evidence"][0]["reference"] == "7"  # type: ignore[index]
    run_json(db_path, capsys, "claims", "claim", "submit", number)
    run_json(db_path, capsys, "claims", "claim", "review", number)
    claim = run_json(db_path, capsys, "claims", "claim", "approve", number)
    assert claim["approved_cents"] == 172_000  # type: ignore[index]
    claim = run_json(
        db_path,
        capsys,
        "claims",
        "claim",
        "payout",
        number,
        "1720.00",
        "--date",
        "2026-12-24",
        "--reference",
        "WIRE-881",
    )
    assert claim["status"] == "paid"  # type: ignore[index]
    claim = run_json(db_path, capsys, "claims", "claim", "close", number)
    assert claim["status"] == "closed"  # type: ignore[index]
    summary = run_json(db_path, capsys, "claims", "report", "recovery")
    assert summary["payout_cents"] == 172_000  # type: ignore[index]
    utilization = run_json(db_path, capsys, "claims", "report", "utilization")
    assert utilization[0]["remaining_limit_cents"] == 828_000  # type: ignore[index]
    listed = run_json(db_path, capsys, "claims", "claim", "list", "--status", "closed")
    assert [row["number"] for row in listed] == [number]  # type: ignore[union-attr]


def test_claims_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "claims", "policy", "show", "NOPE") == 3
    run_json(
        db_path,
        capsys,
        "claims",
        "policy",
        "add",
        "EXC-2026",
        "Northgate Insurance",
        "excursion",
        "--limit",
        "10000.00",
        "--valid-from",
        "2026-01-01",
        "--valid-to",
        "2026-12-31",
    )
    # Incident outside the policy window is a validation error.
    assert (
        run(
            db_path,
            "claims",
            "claim",
            "create",
            "EXC-2026",
            "excursion",
            "2025-12-20T02:00:00Z",
            "2025-12-20T09:30:00Z",
        )
        == 2
    )
    conn = sqlite3.connect(db_path)
    actions = [
        row[0]
        for row in conn.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'claims.%' ORDER BY id"
        )
    ]
    conn.close()
    assert actions == ["claims.policy.create"]
