"""Service tests for customer statement packs and the pack registry."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import (
    billing_extras,
    billing_extras_apply,
    billing_invoices,
    portal,
    portal_reports,
)
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.portal_schema import apply_portal_schema
from helpers import seed_customer, seed_lot, seed_product
from test_billing_extras import seed_invoice

JAN = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_portal_schema(conn)
    yield conn


def seed_payment(
    conn: sqlite3.Connection, invoice_id: int, amount: int, day: str, method: str = "bank"
) -> None:
    conn.execute(
        "INSERT INTO payments (invoice_id, amount_cents, method, received_at, created_at) "
        "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (invoice_id, amount, method, f"{day}T10:00:00Z"),
    )
    conn.execute(
        "UPDATE invoices SET paid_cents = paid_cents + ? WHERE id = ?", (amount, invoice_id)
    )
    conn.commit()


def build_scenario(conn: sqlite3.Connection) -> int:
    """December invoice part-paid; January invoice, credit, payments,
    stored stock, and one on-time shipped order."""
    customer_id = seed_customer(conn, "ACME")
    december = seed_invoice(
        conn,
        customer_id,
        "INV-2025-0001",
        total_cents=10000,
        issued_at="2025-12-05T09:00:00Z",
        due_at="2026-01-04",
        lines=[("Storage December", 10000)],
    )
    seed_payment(conn, december, 4000, "2025-12-20")
    seed_invoice(
        conn,
        customer_id,
        "INV-2026-0001",
        total_cents=8000,
        issued_at="2026-01-05T09:00:00Z",
        due_at="2026-02-04",
        lines=[("Storage January", 8000)],
    )
    note = billing_extras.issue_credit_note(
        conn,
        "INV-2025-0001",
        reason="December overbilling",
        amount_cents=2000,
        issued_at="2026-01-10",
    )
    billing_extras_apply.apply_credit(
        conn, note["number"], "INV-2026-0001", amount_cents=1500, applied_at="2026-01-12"
    )
    billing_invoices.record_payment(
        conn, "INV-2026-0001", amount_cents=3000, received_at="2026-01-15"
    )
    billing_extras_apply.refund_credit(conn, note["number"], refunded_at="2026-01-20")

    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "L1")
    for kind, qty, day in (("receive", 100, "2026-01-01"), ("pick", -10, "2026-01-11")):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
            (kind, lot_id, qty, f"{day}T08:00:00Z"),
        )
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
        "shipped_at, created_at) VALUES (?, 'ORD-1', 'shipped', "
        "'2026-01-11T08:00:00Z', '2026-01-11T07:00:00Z', '2026-01-10T08:00:00Z')",
        (customer_id,),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 10, 10, 10)",
        (int(cursor.lastrowid or 0), product_id),
    )
    conn.commit()
    return customer_id


def test_schema_guard_is_typed(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    pconn.execute("DROP TABLE portal_packs")
    pconn.commit()
    with pytest.raises(DatabaseError):
        portal.export_statement_pack(pconn, "ACME", tmp_path / "pack", **JAN)
    with pytest.raises(DatabaseError):
        portal.list_statement_packs(pconn)
    with pytest.raises(DatabaseError):
        portal.get_statement_pack(pconn, "PACK-2026-0001")
    with pytest.raises(DatabaseError):
        portal_reports.pack_coverage(pconn, **JAN)
    # Pure reads do not need the registry.
    document = portal.build_statement_pack(pconn, "ACME", **JAN)
    assert document["statement"]["closing_balance_cents"] == 9500
    summary = portal_reports.customer_summary(pconn, "ACME", **JAN)
    assert summary["latest_pack"] is None


def test_build_statement_pack_document(pconn: sqlite3.Connection) -> None:
    build_scenario(pconn)
    document = portal.build_statement_pack(pconn, "acme", **JAN)
    assert document["kind"] == "statement_pack"
    assert document["customer"]["code"] == "ACME"
    statement = document["statement"]
    assert statement["opening_balance_cents"] == 6000
    assert statement["closing_balance_cents"] == 9500
    assert statement["net_owed_cents"] == 9500

    assert [invoice["number"] for invoice in document["invoices"]] == ["INV-2026-0001"]
    assert document["invoices"][0]["lines"][0]["description"] == "Storage January"

    open_invoices = {invoice["number"]: invoice for invoice in document["open_invoices"]}
    assert open_invoices["INV-2025-0001"]["balance_as_of_cents"] == 6000
    assert open_invoices["INV-2025-0001"]["overdue_as_of"] is True
    assert open_invoices["INV-2026-0001"]["balance_as_of_cents"] == 3500
    assert open_invoices["INV-2026-0001"]["overdue_as_of"] is False

    assert len(document["credit_notes"]) == 1
    assert document["credit_notes"][0]["unapplied_cents"] == 0
    assert [(p["date"], p["method"], p["amount_cents"]) for p in document["payments"]] == [
        ("2026-01-12", "credit", 1500),
        ("2026-01-15", "bank", 3000),
    ]

    storage = document["storage"]
    assert storage["unit_days"] == 2890  # 100 units x 10 days, then 90 x 21
    assert storage["closing_units"] == 90
    assert storage["receiving_units"] == 100
    assert storage["picking_units"] == 10
    assert storage["shipped_orders"] == 1

    sla = document["sla"]
    assert sla["available"] is True
    assert sla["otif_bp"] == 10000
    assert sla["fill_rate_bp"] == 10000
    assert sla["breach_count"] == 0
    # No service level configured: facts show, no verdict is invented.
    assert sla["configured"] is False
    assert sla["otif_target_bp"] is None
    assert sla["met"] is None


def test_export_pack_and_verify(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    out = tmp_path / "pack-acme"
    result = portal.export_statement_pack(pconn, "ACME", out, actor="ops", **JAN)
    assert result["number"] == "PACK-2026-0001"
    assert result["regenerated"] is False
    assert result["customer_code"] == "ACME"
    assert result["closing_balance_cents"] == 9500
    assert result["generated_by"] == "ops"
    assert sorted(path.name for path in out.iterdir()) == [
        "credit_notes.csv",
        "entries.csv",
        "invoice_lines.csv",
        "invoices.csv",
        "manifest.json",
        "open_invoices.csv",
        "payments.csv",
        "sla_summary.csv",
        "statement.json",
        "statement.txt",
        "storage_lots.csv",
    ]
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "statement_pack"
    assert manifest["content_sha256"] == result["content_sha256"]
    assert len(manifest["files"]) == 10
    document = json.loads((out / "statement.json").read_text(encoding="utf-8"))
    assert document["statement"]["net_owed_cents"] == 9500
    assert "generated_at" not in document
    assert (out / "entries.csv").read_text(encoding="utf-8").splitlines()[0] == (
        "date,kind,reference,description,amount_cents,running_balance_cents"
    )
    assert "Net amount owed" not in (out / "statement.txt").read_text(encoding="utf-8")

    verified = portal.verify_statement_pack(out)
    assert verified["ok"] is True
    assert verified["problems"] == []
    assert verified["files_checked"] == 10
    assert verified["customer_code"] == "ACME"

    actions = [
        row["action"]
        for row in pconn.execute("SELECT action FROM audit_log WHERE action = 'portal.pack_export'")
    ]
    assert actions == ["portal.pack_export"]


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}


def test_regeneration_identical_bytes_and_number(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    first_dir = tmp_path / "pack-a"
    first = portal.export_statement_pack(pconn, "ACME", first_dir, **JAN)
    before = _snapshot(first_dir)

    # In place, without overwrite: the directory already holds this pack.
    again = portal.export_statement_pack(pconn, "ACME", first_dir, **JAN)
    assert again["number"] == first["number"]
    assert again["regenerated"] is True
    assert _snapshot(first_dir) == before

    # Elsewhere: byte-identical bundle, same registered pack.
    second_dir = tmp_path / "pack-b"
    second = portal.export_statement_pack(pconn, "ACME", second_dir, **JAN)
    assert second["number"] == first["number"]
    assert second["regenerated"] is True
    assert _snapshot(second_dir) == before
    assert len(portal.list_statement_packs(pconn)) == 1


def test_changed_contents_register_new_pack(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    out = tmp_path / "pack-acme"
    first = portal.export_statement_pack(pconn, "ACME", out, **JAN)
    billing_invoices.record_payment(
        pconn, "INV-2026-0001", amount_cents=1000, received_at="2026-01-25"
    )
    with pytest.raises(ConflictError):
        portal.export_statement_pack(pconn, "ACME", out, **JAN)
    second = portal.export_statement_pack(pconn, "ACME", out, overwrite=True, **JAN)
    assert second["number"] == "PACK-2026-0002"
    assert second["regenerated"] is False
    assert second["content_sha256"] != first["content_sha256"]
    assert second["closing_balance_cents"] == 8500
    packs = portal.list_statement_packs(pconn, customer_code="ACME")
    assert [pack["number"] for pack in packs] == ["PACK-2026-0002", "PACK-2026-0001"]


def test_export_conflict_and_symlink(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "notes.txt").write_text("not a pack", encoding="utf-8")
    with pytest.raises(ConflictError):
        portal.export_statement_pack(pconn, "ACME", occupied, **JAN)
    result = portal.export_statement_pack(pconn, "ACME", occupied, overwrite=True, **JAN)
    assert result["number"] == "PACK-2026-0001"

    link = tmp_path / "pack-link"
    link.symlink_to(occupied, target_is_directory=True)
    with pytest.raises(ValidationError):
        portal.export_statement_pack(pconn, "ACME", link, overwrite=True, **JAN)

    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ConflictError):
        portal.export_statement_pack(pconn, "ACME", a_file, overwrite=True, **JAN)


def test_verify_detects_tamper_and_missing(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    out = tmp_path / "pack-acme"
    portal.export_statement_pack(pconn, "ACME", out, **JAN)

    payments = out / "payments.csv"
    payments.write_bytes(payments.read_bytes() + b"tampered\n")
    verified = portal.verify_statement_pack(out)
    assert verified["ok"] is False
    assert any("checksum mismatch: payments.csv" in p for p in verified["problems"])

    (out / "entries.csv").unlink()
    verified = portal.verify_statement_pack(out)
    assert any("missing file: entries.csv" in p for p in verified["problems"])

    with pytest.raises(ValidationError):
        portal.verify_statement_pack(tmp_path / "nowhere")

    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["kind"] = "portal_bundle"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    verified = portal.verify_statement_pack(out)
    assert verified["ok"] is False
    assert any("manifest kind" in p for p in verified["problems"])


def test_verify_rejects_unsafe_manifest_names(tmp_path: Path) -> None:
    out = tmp_path / "evil"
    out.mkdir()
    payload = b"secret"
    manifest = {
        "kind": "statement_pack",
        "customer_code": "ACME",
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        "content_sha256": "0" * 64,
        "files": [
            {
                "name": "../secret.txt",
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ],
    }
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    verified = portal.verify_statement_pack(out)
    assert verified["ok"] is False
    assert any("unsafe file name" in p for p in verified["problems"])


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        ("2026-01", ("2026-01-01", "2026-01-31")),
        ("2024-02", ("2024-02-01", "2024-02-29")),
        ("2026-12", ("2026-12-01", "2026-12-31")),
    ],
)
def test_month_window(month: str, expected: tuple[str, str]) -> None:
    assert portal.month_window(month) == expected


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "Jan 2026", "2026/01", "", "2026-00"])
def test_month_window_rejects(month: str) -> None:
    with pytest.raises(ValidationError):
        portal.month_window(month)


def test_summary_and_coverage(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    seed_customer(pconn, "BETA")
    seed_customer(pconn, "GONE", status="closed")

    summary = portal_reports.customer_summary(pconn, "ACME", **JAN)
    assert summary["invoiced_cents"] == 8000
    assert summary["paid_cents"] == 4500
    assert summary["credited_cents"] == 2000
    assert summary["net_owed_cents"] == 9500
    assert summary["open_invoice_count"] == 2
    assert summary["open_balance_cents"] == 9500
    assert summary["overdue_invoice_count"] == 1
    assert summary["overdue_balance_cents"] == 6000
    assert summary["storage_unit_days"] == 2890
    assert summary["sla_met"] is None
    assert summary["latest_pack"] is None

    coverage = portal_reports.pack_coverage(pconn, **JAN)
    assert coverage["customer_count"] == 2  # closed customer excluded
    assert coverage["covered_count"] == 0
    assert coverage["missing_customer_codes"] == ["ACME", "BETA"]

    portal.export_statement_pack(pconn, "ACME", tmp_path / "pack-acme", **JAN)
    summary = portal_reports.customer_summary(pconn, "ACME", **JAN)
    assert summary["latest_pack"]["number"] == "PACK-2026-0001"
    assert summary["latest_pack"]["pack_count"] == 1
    coverage = portal_reports.pack_coverage(pconn, **JAN)
    assert coverage["covered_count"] == 1
    assert coverage["missing_customer_codes"] == ["BETA"]
    acme = next(row for row in coverage["customers"] if row["customer_code"] == "ACME")
    assert acme["has_pack"] is True
    assert acme["net_owed_cents"] == 9500


def test_list_and_get_pack(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    portal.export_statement_pack(pconn, "ACME", tmp_path / "pack-acme", **JAN)
    pack = portal.get_statement_pack(pconn, "pack-2026-0001")
    assert pack["number"] == "PACK-2026-0001"
    assert pack["file_count"] == 10
    assert pack["total_bytes"] > 0
    with pytest.raises(NotFoundError):
        portal.get_statement_pack(pconn, "PACK-2026-9999")
    assert portal.list_statement_packs(pconn, customer_code="ACME", limit=1, offset=1) == []
    with pytest.raises(ValidationError):
        portal.list_statement_packs(pconn, limit=0)


def test_sla_unavailable_without_tables(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    build_scenario(pconn)
    pconn.execute("DROP TABLE customer_service_levels")
    pconn.commit()
    document = portal.build_statement_pack(pconn, "ACME", **JAN)
    assert document["sla"] == {"available": False, "configured": False}
    out = tmp_path / "pack-acme"
    portal.export_statement_pack(pconn, "ACME", out, **JAN)
    assert "available,0," in (out / "sla_summary.csv").read_text(encoding="utf-8")
    assert portal.verify_statement_pack(out)["ok"] is True


def test_period_validation_and_unknown_customer(pconn: sqlite3.Connection) -> None:
    build_scenario(pconn)
    with pytest.raises(ValidationError):
        portal.build_statement_pack(
            pconn, "ACME", period_start="2026-02-01", period_end="2026-01-01"
        )
    with pytest.raises(NotFoundError):
        portal.build_statement_pack(pconn, "NOPE", **JAN)
    with pytest.raises(ValidationError):
        portal_reports.pack_coverage(pconn, period_start="2026-02-01", period_end="2026-01-01")
