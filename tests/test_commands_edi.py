"""CLI tests for the edi command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.edi_schema import apply_edi_schema
from helpers import seed_customer, seed_product
from test_edi import make_940, order_body, seed_shipped_order, transaction


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_edi_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    seed_product(conn, customer_id, "SKU-1")
    conn.close()
    return str(path)


def test_edi_stage_apply_flow(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox = tmp_path / "acme-940.edi"
    inbox.write_text(make_940(transaction("ORD-1001", *order_body())), encoding="utf-8")
    summary = run_json(db_path, capsys, "edi", "stage", str(inbox))
    assert summary["status"] == "staged"
    assert summary["error_count"] == 0
    interchange_id = summary["interchange_id"]

    # Re-staging the same file is a typed conflict (exit 4).
    assert run(db_path, "edi", "stage", str(inbox)) == 4
    capsys.readouterr()

    rows = run_json(db_path, capsys, "edi", "list", "--status", "staged")
    assert len(rows) == 1
    assert rows[0]["order_count"] == 1

    detail = run_json(db_path, capsys, "edi", "show", str(interchange_id))
    assert detail["orders"][0]["order_reference"] == "ORD-1001"
    assert detail["orders"][0]["lines"][0]["sku"] == "SKU-1"
    assert detail["errors"] == []

    applied = run_json(db_path, capsys, "edi", "apply", str(interchange_id))
    assert applied["status"] == "applied"
    assert applied["applied"] == ["ORD-1001"]

    report = run_json(db_path, capsys, "edi", "report")
    assert report["interchange_count"] == 1
    assert report["staged_orders"]["applied"] == 1


def test_edi_stage_with_errors_exits_1(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox = tmp_path / "bad.edi"
    inbox.write_text(
        make_940(transaction("ORD-1001", *order_body(sku="SKU-404"))),
        encoding="utf-8",
    )
    assert run(db_path, "edi", "stage", str(inbox), "--json") == 1
    capsys.readouterr()
    rows = run_json(db_path, capsys, "edi", "list")
    detail = run_json(db_path, capsys, "edi", "show", str(rows[0]["id"]))
    assert detail["orders"][0]["status"] == "error"
    assert "product not found" in detail["errors"][0]["message"]


def test_edi_ack_writes_945_file(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = db_module.connect(db_path)
    seed_shipped_order(conn)
    conn.close()

    outbox = tmp_path / "out" / "ord-1001-945.edi"
    summary = run_json(db_path, capsys, "edi", "ack", "ORD-1001", "--out", str(outbox))
    assert summary["control_number"] == "000000001"
    text = outbox.read_text(encoding="utf-8")
    assert "ST*945*0001~" in text
    assert "W12*CC*40*CA*SK*SKU-1*LT*LOT-9~" in text

    acks = run_json(db_path, capsys, "edi", "acks", "--reference", "ORD-1001")
    assert len(acks) == 1
    assert acks[0]["receiver_id"] == "ACME"  # no staged 940, customer code

    # Human output prints the advice itself.
    assert run(db_path, "edi", "ack", "ORD-1001") == 0
    assert "IEA*1*000000002~" in capsys.readouterr().out
