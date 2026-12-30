"""Service tests for EDI 940 staging/apply and 945 advice."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import edi, edi_reports, orders
from frostline.edi_schema import apply_edi_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product

ISA = "ISA*00**00**ZZ*ACME-ERP*ZZ*FROSTLINE*261226*0930*U*00401*{control}*0*P*:"
GS = "GS*OW*ACME-ERP*FROSTLINE*20261226*0930*1*X*004010"


def transaction(reference: str, *body: str, control: str = "0001") -> list[str]:
    segments = [f"ST*940*{control}", f"W05*N*{reference}", *body]
    segments.append(f"SE*{len(segments) + 1}*{control}")
    return segments


def order_body(customer: str = "ACME", sku: str = "SKU-1", qty: int = 40) -> list[str]:
    return [
        f"N1*DE*Acme Foods*92*{customer}",
        "LX*1",
        f"W01*{qty}*CA*SK*{sku}",
    ]


def make_940(
    *transactions: list[str],
    control: str = "000000001",
    isa: str | None = None,
    trailer: list[str] | None = None,
) -> str:
    segments = [isa or ISA.format(control=control), GS]
    for entry in transactions:
        segments.extend(entry)
    if trailer is None:
        trailer = [f"GE*{len(transactions)}*1", f"IEA*1*{control}"]
    segments.extend(trailer)
    return "".join(f"{segment}~\n" for segment in segments)


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_edi_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    seed_product(conn, customer_id, "SKU-1")
    seed_product(conn, customer_id, "SKU-2")
    return conn


def test_parse_940_happy_path() -> None:
    text = make_940(
        transaction(
            "ORD-1001",
            "N1*DE*Acme Foods*92*ACME",
            "N1*ST*Acme Depot 4*92*DEPOT-4",
            "G62*10*20261228",
            "N9*PO*PO-778",
            "W27*M*FASTCOLD",
            "NTE*GEN*Keep at -18C",
            "LX*1",
            "W01*40*CA*SK*SKU-1",
            "LX*2",
            "W01*12*EA*VN*SKU-2",
        )
    )
    parsed = edi.parse_940(text)
    assert parsed["sender_id"] == "ACME-ERP"
    assert parsed["control_number"] == "000000001"
    assert parsed["interchange_at"] == "2026-12-26T09:30:00Z"
    assert parsed["envelope_errors"] == []
    (entry,) = parsed["transactions"]
    assert entry["errors"] == []
    spec = entry["order"]
    assert spec["reference"] == "ORD-1001"
    assert spec["customer_code"] == "ACME"
    assert spec["requested_ship_at"] == "2026-12-28T00:00:00Z"
    assert spec["carrier"] == "FASTCOLD"
    assert spec["note"] == "Ship to Acme Depot 4 (DEPOT-4); PO PO-778; Keep at -18C"
    assert [(line["sku"], line["qty_units"], line["uom"]) for line in spec["lines"]] == [
        ("SKU-1", 40, "CA"),
        ("SKU-2", 12, "EA"),
    ]


def test_stage_and_apply_creates_draft_orders(warehouse: sqlite3.Connection) -> None:
    text = make_940(
        transaction("ORD-1001", *order_body()),
        transaction("ORD-1002", *order_body(sku="SKU-2", qty=5), control="0002"),
    )
    summary = edi.stage_940(warehouse, text, source_name="acme.edi", actor="sam")
    assert summary["status"] == "staged"
    assert summary["error_count"] == 0
    assert [entry["status"] for entry in summary["orders"]] == ["staged", "staged"]
    # Staging alone creates no orders.
    with pytest.raises(NotFoundError):
        orders.get_order(warehouse, "ORD-1001")

    applied = edi.apply_interchange(warehouse, summary["interchange_id"], actor="sam")
    assert applied["status"] == "applied"
    assert applied["applied"] == ["ORD-1001", "ORD-1002"]
    order = orders.get_order(warehouse, "ORD-1001")
    assert order["status"] == "draft"
    assert order["qty_ordered"] == 40

    # Re-applying is idempotent.
    again = edi.apply_interchange(warehouse, summary["interchange_id"])
    assert again["status"] == "applied"
    assert again["applied"] == ["ORD-1001", "ORD-1002"]
    assert again["errors"] == []


def test_duplicate_control_number_is_a_conflict(warehouse: sqlite3.Connection) -> None:
    text = make_940(transaction("ORD-1001", *order_body()))
    edi.stage_940(warehouse, text)
    with pytest.raises(ConflictError, match="already staged"):
        edi.stage_940(warehouse, text)
    # The same control number from another sender is a different file.
    other = make_940(
        transaction("ORD-2001", *order_body()),
        isa="ISA*00**00**ZZ*BETA-ERP*ZZ*FROSTLINE*261226*0930*U*00401*000000001*0*P*:",
    )
    assert edi.stage_940(warehouse, other)["sender_id"] == "BETA-ERP"


def test_unknown_refs_are_staged_errors_not_crashes(warehouse: sqlite3.Connection) -> None:
    text = make_940(
        transaction("ORD-1001", *order_body()),
        transaction("ORD-1002", *order_body(customer="NOPE"), control="0002"),
        transaction("ORD-1003", *order_body(sku="SKU-404"), control="0003"),
    )
    summary = edi.stage_940(warehouse, text)
    assert [entry["status"] for entry in summary["orders"]] == ["staged", "error", "error"]
    messages = [error["message"] for entry in summary["orders"] for error in entry["errors"]]
    assert any("customer not found" in message for message in messages)
    assert any("product not found" in message for message in messages)

    applied = edi.apply_interchange(warehouse, summary["interchange_id"])
    assert applied["status"] == "partial"
    assert applied["applied"] == ["ORD-1001"]
    assert applied["skipped_error_orders"] == 2
    detail = edi_reports.get_interchange(warehouse, summary["interchange_id"])
    assert detail["status"] == "partial"
    assert len(detail["errors"]) == 2
    assert {error["segment_tag"] for error in detail["errors"]} == {"N1", "W01"}


def test_envelope_errors_reject_the_file(warehouse: sqlite3.Connection) -> None:
    text = make_940(
        transaction("ORD-1001", *order_body()),
        trailer=["GE*1*1", "IEA*1*000000999"],
    )
    summary = edi.stage_940(warehouse, text)
    assert summary["status"] == "rejected"
    assert summary["envelope_errors"]
    with pytest.raises(StateError, match="rejected"):
        edi.apply_interchange(warehouse, summary["interchange_id"])

    truncated = make_940(transaction("ORD-1002", *order_body()), control="000000002", trailer=[])
    summary = edi.stage_940(warehouse, truncated)
    assert summary["status"] == "rejected"
    assert any("missing IEA" in e["message"] for e in summary["envelope_errors"])


def test_segment_level_errors(warehouse: sqlite3.Connection) -> None:
    body = [
        "N1*DE*Acme Foods*92*ACME",
        "ZZ9*surprise",
        "LX*1",
        "W01*0*CA*SK*SKU-1",
        "LX*2",
        "W01*5*CA*UP*SKU-1",
        "LX*2",
        "LX*3",
        "W01*5*CA*SK*SKU-1",
    ]
    segments = ["ST*940*0001", "W05*C*ORD-1001", *body, "SE*99*0001"]
    summary = edi.stage_940(warehouse, make_940(segments))
    (entry,) = summary["orders"]
    assert entry["status"] == "error"
    messages = " | ".join(error["message"] for error in entry["errors"])
    assert "only N (new order)" in messages
    assert "not part of the Frostline 940 profile" in messages
    assert "quantity must be" in messages
    assert "duplicate LX" in messages
    assert "qualifier must be SK or VN" in messages
    assert "SE01 counts" in messages


def test_existing_and_repeated_references(warehouse: sqlite3.Connection) -> None:
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-1001", lines=[("SKU-1", 1)])
    text = make_940(
        transaction("ORD-1001", *order_body()),
        transaction("ORD-1002", *order_body(), control="0002"),
        transaction("ORD-1002", *order_body(), control="0003"),
    )
    summary = edi.stage_940(warehouse, text)
    assert [entry["status"] for entry in summary["orders"]] == ["error", "staged", "error"]
    messages = [e["message"] for entry in summary["orders"] for e in entry["errors"]]
    assert any("already exists" in message for message in messages)
    assert any("repeats in this file" in message for message in messages)


def test_closed_customer_is_a_staged_error(warehouse: sqlite3.Connection) -> None:
    seed_customer(warehouse, "GONE", status="closed")
    text = make_940(transaction("ORD-1001", *order_body(customer="GONE")))
    summary = edi.stage_940(warehouse, text)
    assert summary["orders"][0]["status"] == "error"
    assert "closed" in summary["orders"][0]["errors"][0]["message"]


def test_parse_rejects_unusable_envelope() -> None:
    with pytest.raises(ValidationError, match="empty"):
        edi.parse_940("  ")
    with pytest.raises(ValidationError, match="must start with an ISA"):
        edi.parse_940("GS*OW*X~")
    with pytest.raises(ValidationError, match="control number"):
        edi.parse_940(make_940(transaction("ORD-1", *order_body()), control="ABC"))
    with pytest.raises(ValidationError, match="sender"):
        edi.parse_940(
            make_940(
                transaction("ORD-1", *order_body()),
                isa="ISA*00**00**ZZ**ZZ*FROSTLINE*261226*0930*U*00401*000000001*0*P*:",
            )
        )


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    for table in (
        "edi_acknowledgements",
        "edi_segment_errors",
        "edi_staged_lines",
        "edi_staged_orders",
        "edi_interchanges",
    ):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError, match="EDI tables are missing"):
        edi.stage_940(conn, make_940(transaction("ORD-1", *order_body())))
    apply_edi_schema(conn)
    apply_edi_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE edi_segment_errors")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_edi_schema(conn)


def test_apply_failure_is_recorded_and_retryable(warehouse: sqlite3.Connection) -> None:
    summary = edi.stage_940(warehouse, make_940(transaction("ORD-1001", *order_body())))
    warehouse.execute("UPDATE products SET status = 'discontinued' WHERE sku = 'SKU-1'")
    warehouse.commit()
    applied = edi.apply_interchange(warehouse, summary["interchange_id"])
    assert applied["applied"] == []
    assert applied["errors"] and "discontinued" in applied["errors"][0]["error"]

    warehouse.execute("UPDATE products SET status = 'active' WHERE sku = 'SKU-1'")
    warehouse.commit()
    retried = edi.apply_interchange(warehouse, summary["interchange_id"])
    assert retried["status"] == "applied"
    assert retried["applied"] == ["ORD-1001"]


def test_stage_from_file(warehouse: sqlite3.Connection, tmp_path: Path) -> None:
    path = tmp_path / "inbox.edi"
    path.write_text(make_940(transaction("ORD-1001", *order_body())), encoding="utf-8")
    summary = edi.stage_940_file(warehouse, path)
    assert summary["status"] == "staged"
    detail = edi_reports.get_interchange(warehouse, summary["interchange_id"])
    assert detail["source_name"] == "inbox.edi"
    with pytest.raises(ValidationError, match="not found"):
        edi.stage_940_file(warehouse, tmp_path / "missing.edi")


def seed_shipped_order(conn: sqlite3.Connection, reference: str = "ORD-1001") -> None:
    customer_id = int(conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    product_id = int(conn.execute("SELECT id FROM products WHERE sku = 'SKU-1'").fetchone()["id"])
    chamber_id = seed_chamber(conn)
    location_id = seed_location(conn, chamber_id)
    lot_id = seed_lot(conn, product_id, "LOT-9")
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, carrier, "
        "tracking, created_at) VALUES (?, ?, 'shipped', '2026-12-26T14:00:00Z', "
        "'FASTCOLD', 'TRACK-99', '2026-12-26T00:00:00Z')",
        (customer_id, reference),
    )
    order_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 40, 40, 40)",
        (order_id, product_id),
    )
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 40, 'shipped', '2026-12-26T00:00:00Z')",
        (int(cursor.lastrowid or 0), lot_id, location_id),
    )
    conn.commit()


def test_generate_945_for_shipped_order(warehouse: sqlite3.Connection) -> None:
    summary = edi.stage_940(warehouse, make_940(transaction("ORD-1001", *order_body())))
    edi.apply_interchange(warehouse, summary["interchange_id"])
    # The staged draft cannot be advised before it ships.
    with pytest.raises(StateError, match="shipped"):
        edi_reports.generate_945(warehouse, "ORD-1001")
    warehouse.execute("DELETE FROM order_lines")
    warehouse.execute("DELETE FROM orders")
    warehouse.commit()
    seed_shipped_order(warehouse)

    advice = edi_reports.generate_945(warehouse, "ORD-1001", actor="sam")
    assert advice["receiver_id"] == "ACME-ERP"  # the 940 sender
    assert advice["control_number"] == "000000001"
    segments = [line for line in advice["text"].splitlines() if line]
    assert segments[0].startswith("ISA*00*")
    assert "GS*SW*FROSTLINE*ACME-ERP*" in segments[1]
    assert "W06*ORD-1001*ACME~" in segments
    assert "G62*11*20261226~" in segments
    assert "W27*M*FASTCOLD~" in segments
    assert "N9*BM*TRACK-99~" in segments
    assert "W12*CC*40*CA*SK*SKU-1*LT*LOT-9~" in segments
    assert segments[-1] == "IEA*1*000000001~"
    assert advice["segment_count"] == len(segments)

    second = edi_reports.generate_945(warehouse, "ORD-1001")
    assert second["control_number"] == "000000002"
    acks = edi_reports.list_acknowledgements(warehouse, reference="ORD-1001")
    assert [ack["control_number"] for ack in acks] == ["000000002", "000000001"]


def test_generate_945_unknown_order(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        edi_reports.generate_945(warehouse, "ORD-404")


def test_list_get_and_report(warehouse: sqlite3.Connection) -> None:
    first = edi.stage_940(warehouse, make_940(transaction("ORD-1001", *order_body())))
    edi.apply_interchange(warehouse, first["interchange_id"])
    edi.stage_940(
        warehouse,
        make_940(transaction("ORD-1002", *order_body(sku="SKU-404")), control="000000002"),
    )
    rows = edi_reports.list_interchanges(warehouse)
    assert [row["control_number"] for row in rows] == ["000000002", "000000001"]
    assert rows[1]["applied_count"] == 1
    assert rows[0]["error_order_count"] == 1
    assert len(edi_reports.list_interchanges(warehouse, status="applied")) == 1
    assert len(edi_reports.list_interchanges(warehouse, search="acme-erp")) == 2

    report = edi_reports.edi_report(warehouse)
    assert report["interchange_count"] == 2
    assert report["staged_orders"] == {"staged": 0, "error": 1, "applied": 1}
    assert report["segment_errors"] == 1
    with pytest.raises(NotFoundError):
        edi_reports.get_interchange(warehouse, 999)
    with pytest.raises(NotFoundError):
        edi.apply_interchange(warehouse, 999)
