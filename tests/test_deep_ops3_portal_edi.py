"""Deep boundary tests for portal statement packs and EDI.

Pack determinism and registry numbering, coverage missing lists,
EDI trailer counts off by one, duplicate control numbers, and the
945 shipped-lot fallback.
"""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

import pytest

from frostline import (
    edi,
    edi_reports,
    portal,
    portal_reports,
)
from frostline.edi_schema import apply_edi_schema
from frostline.errors import ConflictError
from frostline.portal_schema import apply_portal_schema
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product
from test_billing_extras import seed_invoice
from test_edi import make_940, order_body, transaction

JAN = {"period_start": "2026-01-01", "period_end": "2026-01-31"}

# ------------------------------------------------------------------- portal


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_portal_schema(conn)
    return conn


def snapshot(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}


def test_empty_customer_pack_is_deterministic(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_customer(pconn, "ACME")
    first = portal.export_statement_pack(pconn, "ACME", tmp_path / "a", **JAN)
    second = portal.export_statement_pack(pconn, "ACME", tmp_path / "b", **JAN)
    assert first["closing_balance_cents"] == 0
    assert second["regenerated"] is True
    assert second["number"] == first["number"]
    assert snapshot(tmp_path / "a") == snapshot(tmp_path / "b")
    assert portal.verify_statement_pack(tmp_path / "b")["ok"] is True


def test_unrelated_activity_does_not_move_pack(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    acme = seed_customer(pconn, "ACME")
    seed_invoice(pconn, acme, "INV-2026-0001", total_cents=8000, lines=[("Storage", 8000)])
    first = portal.export_statement_pack(pconn, "ACME", tmp_path / "a", **JAN)
    before = snapshot(tmp_path / "a")
    beta = seed_customer(pconn, "BETA")
    seed_invoice(pconn, beta, "INV-2026-0002", total_cents=5000, lines=[("Storage", 5000)])
    again = portal.export_statement_pack(pconn, "ACME", tmp_path / "b", **JAN)
    assert again["regenerated"] is True
    assert again["content_sha256"] == first["content_sha256"]
    assert snapshot(tmp_path / "b") == before


def test_pack_number_year_comes_from_period_end(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_customer(pconn, "ACME")
    december = portal.export_statement_pack(
        pconn, "ACME", tmp_path / "dec", period_start="2025-12-01", period_end="2025-12-31"
    )
    january = portal.export_statement_pack(pconn, "ACME", tmp_path / "jan", **JAN)
    assert december["number"] == "PACK-2025-0001"
    assert january["number"] == "PACK-2026-0001"  # sequence restarts per year


def test_pack_numbering_reconciles_imported_suffixes(
    pconn: sqlite3.Connection, tmp_path: Path
) -> None:
    customer_id = seed_customer(pconn, "ACME")
    for index, number in enumerate(
        ("PACK-2026-0007", "PACK-2026-99999999999", "PACK-2026-IMPORTED")
    ):
        pconn.execute(
            "INSERT INTO portal_packs (number, customer_id, period_start, period_end, "
            "content_sha256, file_count, total_bytes, opening_balance_cents, "
            "closing_balance_cents, net_owed_cents, created_at, updated_at) "
            "VALUES (?, ?, '2025-01-01', '2025-01-31', ?, 1, 1, 0, 0, 0, "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (number, customer_id, chr(ord("a") + index) * 64),
        )
    pconn.commit()
    result = portal.export_statement_pack(pconn, "ACME", tmp_path / "a", **JAN)
    assert result["number"] == "PACK-2026-0008"  # huge/non-digit suffixes ignored


def test_coverage_missing_list_statuses_and_period(
    pconn: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_customer(pconn, "ZULU")
    seed_customer(pconn, "ACME")
    seed_customer(pconn, "HELD", status="suspended")
    seed_customer(pconn, "GONE", status="closed")
    portal.export_statement_pack(
        pconn, "ACME", tmp_path / "dec", period_start="2025-12-01", period_end="2025-12-31"
    )
    coverage = portal_reports.pack_coverage(pconn, **JAN)
    # A December pack does not cover January; suspended still listed,
    # closed excluded; missing sorted by code.
    assert coverage["customer_count"] == 3
    assert coverage["covered_count"] == 0
    assert coverage["missing_customer_codes"] == ["ACME", "HELD", "ZULU"]
    portal.export_statement_pack(pconn, "ZULU", tmp_path / "zulu", **JAN)
    portal.export_statement_pack(pconn, "ACME", tmp_path / "acme", **JAN)
    coverage = portal_reports.pack_coverage(pconn, **JAN)
    assert coverage["missing_customer_codes"] == ["HELD"]
    assert coverage["covered_count"] == 2


def test_coverage_empty_and_changed_pack_count(pconn: sqlite3.Connection, tmp_path: Path) -> None:
    coverage = portal_reports.pack_coverage(pconn, **JAN)
    assert coverage["customer_count"] == 0
    assert coverage["missing_customer_codes"] == []
    acme = seed_customer(pconn, "ACME")
    seed_invoice(pconn, acme, "INV-2026-0001", total_cents=8000, lines=[("Storage", 8000)])
    portal.export_statement_pack(pconn, "ACME", tmp_path / "a", **JAN)
    pconn.execute(
        "INSERT INTO payments (invoice_id, amount_cents, method, received_at, created_at) "
        "SELECT id, 1000, 'bank', '2026-01-20T10:00:00Z', '2026-01-20T10:00:00Z' "
        "FROM invoices WHERE number = 'INV-2026-0001'"
    )
    pconn.execute("UPDATE invoices SET paid_cents = paid_cents + 1000")
    pconn.commit()
    second = portal.export_statement_pack(pconn, "ACME", tmp_path / "b", **JAN)
    coverage = portal_reports.pack_coverage(pconn, **JAN)
    row = coverage["customers"][0]
    assert row["pack_count"] == 2
    assert row["latest_pack_number"] == second["number"]
    assert row["closing_balance_cents"] == 7000


def test_verify_content_hash_tamper_and_extra_file(
    pconn: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_customer(pconn, "ACME")
    out = tmp_path / "pack"
    portal.export_statement_pack(pconn, "ACME", out, **JAN)
    (out / "operator-notes.txt").write_text("extra files are not manifest files")
    assert portal.verify_statement_pack(out)["ok"] is True
    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["content_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    verified = portal.verify_statement_pack(out)
    assert verified["ok"] is False
    assert any("content hash mismatch" in problem for problem in verified["problems"])


def test_summary_reconciles_with_document(pconn: sqlite3.Connection) -> None:
    rng = random.Random(7)
    acme = seed_customer(pconn, "ACME")
    for index in range(6):
        total = rng.randrange(1000, 20000)
        invoice_id = seed_invoice(
            pconn,
            acme,
            f"INV-2026-{index + 1:04d}",
            total_cents=total,
            issued_at=f"2026-01-{index + 2:02d}T09:00:00Z",
            due_at="2026-01-20" if index % 2 else "2026-02-20",
            lines=[("Storage", total)],
        )
        paid = rng.randrange(0, total)
        if paid:
            pconn.execute(
                "INSERT INTO payments (invoice_id, amount_cents, method, received_at, "
                "created_at) VALUES (?, ?, 'bank', '2026-01-25T10:00:00Z', "
                "'2026-01-25T10:00:00Z')",
                (invoice_id, paid),
            )
            pconn.execute(
                "UPDATE invoices SET paid_cents = paid_cents + ? WHERE id = ?",
                (paid, invoice_id),
            )
    pconn.commit()
    document = portal.build_statement_pack(pconn, "ACME", **JAN)
    summary = portal_reports.customer_summary(pconn, "ACME", **JAN)
    assert summary["invoiced_cents"] == document["statement"]["invoiced_cents"]
    assert summary["net_owed_cents"] == document["statement"]["net_owed_cents"]
    assert summary["open_balance_cents"] == sum(
        invoice["balance_as_of_cents"] for invoice in document["open_invoices"]
    )
    assert summary["overdue_balance_cents"] == sum(
        invoice["balance_as_of_cents"]
        for invoice in document["open_invoices"]
        if invoice["overdue_as_of"]
    )
    assert summary["invoice_count"] == 6


# ---------------------------------------------------------------------- EDI


@pytest.fixture()
def edi_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_edi_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    seed_product(conn, customer_id, "SKU-1")
    seed_product(conn, customer_id, "SKU-2")
    return conn


def parse_errors(text: str) -> list[str]:
    parsed = edi.parse_940(text)
    messages = [error["message"] for error in parsed["envelope_errors"]]
    for entry in parsed["transactions"]:
        messages.extend(error["message"] for error in entry["errors"])
    return messages


@pytest.mark.parametrize("se_count", [5, 7])
def test_se_count_off_by_one(se_count: int) -> None:
    body = ["ST*940*0001", "W05*N*ORD-1", *order_body(), f"SE*{se_count}*0001"]
    assert len(body) == 6  # the true count the trailer must repeat
    messages = parse_errors(make_940(body))
    assert any("SE01 counts" in message for message in messages)


def test_se_count_exact_and_control_mismatch() -> None:
    assert parse_errors(make_940(transaction("ORD-1", *order_body()))) == []
    body = ["ST*940*0001", "W05*N*ORD-1", *order_body(), "SE*6*0002"]
    messages = parse_errors(make_940(body))
    assert any("SE02 control" in message for message in messages)
    assert not any("SE01" in message for message in messages)


@pytest.mark.parametrize(
    ("trailer", "fragment"),
    [
        (["GE*0*1", "IEA*1*000000001"], "GE01 counts"),
        (["GE*2*1", "IEA*1*000000001"], "GE01 counts"),
        (["GE*1*2", "IEA*1*000000001"], "GE02 control"),
        (["GE*1*1", "IEA*0*000000001"], "IEA01 counts"),
        (["GE*1*1", "IEA*2*000000001"], "IEA01 counts"),
        (["GE*1*1", "IEA*1*000000002"], "IEA02 control"),
    ],
)
def test_trailer_counts_and_controls(trailer: list[str], fragment: str) -> None:
    text = make_940(transaction("ORD-1", *order_body()), trailer=trailer)
    assert any(fragment in message for message in parse_errors(text))


def test_iea_control_leading_zeros_agree() -> None:
    text = make_940(transaction("ORD-1", *order_body()), trailer=["GE*1*1", "IEA*1*1"])
    assert parse_errors(text) == []


def test_duplicate_control_exact_string_only(edi_conn: sqlite3.Connection) -> None:
    edi.stage_940(edi_conn, make_940(transaction("ORD-1", *order_body())))
    with pytest.raises(ConflictError, match="already staged"):
        edi.stage_940(edi_conn, make_940(transaction("ORD-2", *order_body())))
    # Same sender, next control number: a new file.
    edi.stage_940(edi_conn, make_940(transaction("ORD-2", *order_body()), control="000000002"))
    # Control "1" is a different string from "000000001" and stages.
    summary = edi.stage_940(
        edi_conn,
        make_940(
            transaction("ORD-3", *order_body()),
            isa="ISA*00**00**ZZ*ACME-ERP*ZZ*FROSTLINE*261226*0930*U*00401*1*0*P*:",
            trailer=["GE*1*1", "IEA*1*1"],
        ),
    )
    assert summary["control_number"] == "1"


def shipped_order(
    conn: sqlite3.Connection,
    *,
    reference: str = "ORD-1",
    status: str = "shipped",
    carrier: str = "",
    tracking: str = "",
    lines: list[tuple[str, int]] | None = None,
) -> int:
    customer_id = int(conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, carrier, "
        "tracking, created_at) VALUES (?, ?, ?, '2026-12-26T14:00:00Z', ?, ?, "
        "'2026-12-26T00:00:00Z')",
        (customer_id, reference, status, carrier, tracking),
    )
    order_id = int(cursor.lastrowid or 0)
    for sku, qty_shipped in lines or [("SKU-1", 40)]:
        product_id = int(
            conn.execute("SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()["id"]
        )
        conn.execute(
            "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
            "qty_shipped) VALUES (?, ?, ?, ?, ?)",
            (order_id, product_id, max(1, qty_shipped), qty_shipped, qty_shipped),
        )
    conn.commit()
    return order_id


def add_allocation(
    conn: sqlite3.Connection, *, sku: str, lot_code: str, qty: int, status: str
) -> None:
    existing = conn.execute(
        "SELECT id FROM locations WHERE code = ?", (f"L-{lot_code}",)
    ).fetchone()
    if existing is not None:
        location_id = int(existing["id"])
    else:
        chamber_id = seed_chamber(conn, f"FZ-{lot_code}")
        location_id = seed_location(conn, chamber_id, f"L-{lot_code}")
    product_id = int(conn.execute("SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()["id"])
    lot_row = conn.execute(
        "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?", (product_id, lot_code)
    ).fetchone()
    lot_id = int(lot_row["id"]) if lot_row is not None else seed_lot(conn, product_id, lot_code)
    line_id = int(
        conn.execute(
            "SELECT ol.id FROM order_lines ol JOIN products p ON p.id = ol.product_id "
            "WHERE p.sku = ? ORDER BY ol.id DESC LIMIT 1",
            (sku,),
        ).fetchone()["id"]
    )
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, '2026-12-26T00:00:00Z')",
        (line_id, lot_id, location_id, qty, status),
    )
    conn.commit()


def w12_segments(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("W12*")]


def test_ack_fallback_without_allocations(edi_conn: sqlite3.Connection) -> None:
    shipped_order(edi_conn, lines=[("SKU-1", 40), ("SKU-2", 0)])
    advice = edi_reports.generate_945(edi_conn, "ORD-1")
    # No shipped allocations: shipped line quantities, no lot element,
    # and the zero-shipped line is omitted entirely.
    assert w12_segments(advice["text"]) == ["W12*CC*40*CA*SK*SKU-1~"]
    assert advice["receiver_id"] == "ACME"  # no 940 sender: customer code
    assert "W27*" not in advice["text"]  # empty carrier/tracking omitted
    assert "N9*" not in advice["text"]


def test_ack_allocations_group_by_lot_and_skip_fallback(
    edi_conn: sqlite3.Connection,
) -> None:
    shipped_order(edi_conn, lines=[("SKU-1", 40), ("SKU-2", 7)])
    add_allocation(edi_conn, sku="SKU-1", lot_code="LOT-A", qty=15, status="shipped")
    add_allocation(edi_conn, sku="SKU-1", lot_code="LOT-A", qty=10, status="shipped")
    add_allocation(edi_conn, sku="SKU-1", lot_code="LOT-B", qty=15, status="shipped")
    # SKU-2 has only a reserved allocation: with shipped allocations
    # present the fallback does not run, so SKU-2 is absent.
    add_allocation(edi_conn, sku="SKU-2", lot_code="LOT-C", qty=7, status="reserved")
    advice = edi_reports.generate_945(edi_conn, "ORD-1")
    assert w12_segments(advice["text"]) == [
        "W12*CC*25*CA*SK*SKU-1*LT*LOT-A~",
        "W12*CC*15*CA*SK*SKU-1*LT*LOT-B~",
    ]


def test_ack_reserved_only_allocations_fall_back(edi_conn: sqlite3.Connection) -> None:
    shipped_order(edi_conn, status="delivered", lines=[("SKU-1", 12)])
    add_allocation(edi_conn, sku="SKU-1", lot_code="LOT-A", qty=12, status="picked")
    advice = edi_reports.generate_945(edi_conn, "ORD-1")
    assert w12_segments(advice["text"]) == ["W12*CC*12*CA*SK*SKU-1~"]


def test_ack_segment_count_matches_trailer(edi_conn: sqlite3.Connection) -> None:
    shipped_order(
        edi_conn, carrier="FASTCOLD", tracking="TRACK-1", lines=[("SKU-1", 5), ("SKU-2", 3)]
    )
    advice = edi_reports.generate_945(edi_conn, "ORD-1")
    segments = [line for line in advice["text"].splitlines() if line]
    assert advice["segment_count"] == len(segments)
    se = next(line for line in segments if line.startswith("SE*"))
    body = segments[segments.index("ST*945*0001~") : segments.index(se) + 1]
    assert se == f"SE*{len(body)}*0001~"
    assert segments[-2] == "GE*1*1~"
    assert segments[-1] == "IEA*1*000000001~"


def test_seeded_interchange_applies_every_unit(edi_conn: sqlite3.Connection) -> None:
    rng = random.Random(940)
    transactions = []
    expected_units = 0
    for index in range(12):
        qty = rng.randint(1, 90)
        sku = rng.choice(["SKU-1", "SKU-2"])
        expected_units += qty
        transactions.append(
            transaction(
                f"ORD-{index + 1:04d}",
                *order_body(sku=sku, qty=qty),
                control=f"{index + 1:04d}",
            )
        )
    text = make_940(*transactions)
    parsed = edi.parse_940(text)
    assert parsed["envelope_errors"] == []
    assert parsed["segment_count"] == 2 + sum(len(entry) for entry in transactions) + 2
    summary = edi.stage_940(edi_conn, text)
    applied = edi.apply_interchange(edi_conn, summary["interchange_id"])
    assert applied["status"] == "applied"
    assert len(applied["applied"]) == 12
    row = edi_conn.execute(
        "SELECT COALESCE(SUM(qty_ordered), 0) AS units FROM order_lines"
    ).fetchone()
    assert int(row["units"]) == expected_units
