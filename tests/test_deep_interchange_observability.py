"""Deep edge-case tests for interchange and observability.

Round-4 test-density unit: Code 39 label boundaries, audit/stock and
fixed-width shipment feed escaping and control totals, and
health/metrics degraded paths.
Billing-extras tests live in test_deep_billing.py.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from frostline import (
    interchange_feed,
    interchange_labels,
)
from frostline.errors import NotFoundError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

NOW = "2026-01-01T00:00:00Z"


# -- labels ---------------------------------------------------------------------


def test_code39_checksum_known_values() -> None:
    assert interchange_labels.code39_checksum("A") == "A"  # value 10
    assert interchange_labels.code39_checksum("0") == "0"
    assert interchange_labels.code39_checksum("") == "0"
    # C=12, O=24, D=13, E=14, 3, 9 -> 75 mod 43 = 32 -> 'W'
    assert interchange_labels.code39_checksum("CODE39") == "W"
    with pytest.raises(ValidationError, match="cannot be encoded"):
        interchange_labels.code39_checksum("lower_")


def test_sanitize_label_code() -> None:
    assert interchange_labels.sanitize_label_code("lot_2601/a") == "LOT-2601/A"
    assert interchange_labels.sanitize_label_code("__--__") == "-"
    # Edge separators strip; interior spaces are Code 39 characters.
    assert interchange_labels.sanitize_label_code("  A  B  ") == "A  B"
    assert interchange_labels.sanitize_label_code("-A-") == "A"
    assert interchange_labels.sanitize_label_code("PEAS-1KG") == "PEAS-1KG"


def test_code39_encode_framing_and_validation() -> None:
    encoded = interchange_labels.code39_encode("ABC", checksum=False)
    assert encoded["human_readable"] == "*ABC*"
    assert encoded["check_character"] == ""
    assert encoded["barcode"].startswith("    ")
    assert encoded["barcode"].endswith("    ")
    with_check = interchange_labels.code39_encode("ABC")
    assert with_check["human_readable"] == f"*ABC{with_check['check_character']}*"
    with pytest.raises(ValidationError, match="must not be empty"):
        interchange_labels.code39_encode("")
    with pytest.raises(ValidationError, match="sanitize"):
        interchange_labels.code39_encode("A_B")


def test_lot_label_quantities_and_missing_stock(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    first = seed_location(conn, chamber_id, "A-01")
    second = seed_location(conn, chamber_id, "A-02")
    seed_stock_row(conn, lot_id=lot_id, location_id=first, qty=30, reserved=5)
    seed_stock_row(conn, lot_id=lot_id, location_id=second, qty=20)
    label = interchange_labels.lot_label(conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1")
    assert label["qty_units"] == 50
    assert label["reserved_units"] == 5
    assert label["location_code"] == "ALL LOCATIONS"
    assert "NO EXPIRY" in label["text"]
    at_slot = interchange_labels.lot_label(
        conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1", location_code="A-01"
    )
    assert at_slot["qty_units"] == 30
    empty = seed_location(conn, chamber_id, "A-03")
    assert empty
    with pytest.raises(NotFoundError):
        interchange_labels.lot_label(
            conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1", location_code="A-03"
        )
    with pytest.raises(NotFoundError):
        interchange_labels.lot_label(conn, customer_code="ACME", sku="PEAS", lot_code="NOPE")


def test_location_label_unlimited_capacity_and_address(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    seed_location(
        conn,
        chamber_id,
        "BULK-1",
        kind="bulk",
        capacity_units=0,
        aisle="A",
        rack="1",
        level="2",
        position="3",
    )
    label = interchange_labels.location_label(conn, location_code="bulk-1")
    assert label["capacity_units"] == 0
    assert "CAPACITY UNLIMITED" in label["text"]
    assert "AISLE A" in label["text"]
    with pytest.raises(NotFoundError):
        interchange_labels.location_label(conn, location_code="NOPE")


def test_label_sheet_source_validation_and_paging(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    for index in range(5):
        seed_location(conn, chamber_id, f"A-0{index}")
    with pytest.raises(ValidationError, match="exactly one"):
        interchange_labels.label_sheet(conn)
    with pytest.raises(ValidationError, match="exactly one"):
        interchange_labels.label_sheet(conn, location_prefix="A", chamber_code="FZ-01")
    with pytest.raises(ValidationError, match="columns"):
        interchange_labels.label_sheet(conn, chamber_code="FZ-01", columns=0)
    with pytest.raises(NotFoundError):
        interchange_labels.label_sheet(conn, chamber_code="NOPE")
    sheet = interchange_labels.label_sheet(conn, chamber_code="FZ-01", columns=2, rows_per_page=2)
    assert sheet["label_count"] == 5
    assert sheet["text"].count("\f") == 1  # 4 per page, then a second page
    empty = interchange_labels.label_sheet(conn, location_prefix="ZZZ")
    assert empty["label_count"] == 0
    assert empty["text"] == ""


def test_label_sheet_prefix_escapes_like_wildcards(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    seed_location(conn, chamber_id, "A-01")
    seed_location(conn, chamber_id, "AXB-01")
    # "_" in the prefix is a literal underscore, not a LIKE wildcard:
    # it must not match "AXB-01" (or "A-01").
    sheet = interchange_labels.label_sheet(conn, location_prefix="A_")
    assert sheet["label_count"] == 0
    sheet = interchange_labels.label_sheet(conn, location_prefix="A-")
    assert sheet["label_count"] == 1


# -- feeds ------------------------------------------------------------------------


def seed_audit(conn: sqlite3.Connection, actor: str, entity: str, at: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, 'test.action', ?, 'E1', ?, ?)",
        (actor, entity, detail, at),
    )
    conn.commit()


def test_audit_feed_filters_and_detail_decoding(conn: sqlite3.Connection) -> None:
    seed_audit(conn, "sam", "order", "2026-01-01T08:00:00Z", '{"qty": 5}')
    seed_audit(conn, "lee", "invoice", "2026-01-02T08:00:00Z", "plain note")
    seed_audit(conn, "sam", "order", "2026-01-03T08:00:00Z", "{broken json")
    events = interchange_feed.audit_feed(conn)
    assert events[0]["detail"] == {"qty": 5}
    assert events[1]["detail"] == "plain note"
    assert events[2]["detail"] == "{broken json"
    assert len(interchange_feed.audit_feed(conn, actor="sam")) == 2
    assert len(interchange_feed.audit_feed(conn, entity="invoice")) == 1
    window = interchange_feed.audit_feed(conn, since="2026-01-02", until="2026-01-02T23:59:59Z")
    assert [event["actor"] for event in window] == ["lee"]
    assert len(interchange_feed.audit_feed(conn, limit=2)) == 2
    with pytest.raises(ValidationError, match="limit"):
        interchange_feed.audit_feed(conn, limit=0)


def test_audit_feed_jsonl_shape(conn: sqlite3.Connection) -> None:
    assert interchange_feed.audit_feed_jsonl(conn) == ""
    seed_audit(conn, "sam", "order", "2026-01-01T08:00:00Z", "{}")
    text = interchange_feed.audit_feed_jsonl(conn)
    assert text.endswith("\n")
    parsed = json.loads(text)
    assert parsed["actor"] == "sam"
    assert parsed["detail"] == {}


def test_stock_changes_aggregation_and_ship_separation(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    first = seed_location(conn, chamber_id, "A-01")
    second = seed_location(conn, chamber_id, "A-02")
    seed_stock_row(conn, lot_id=lot_id, location_id=second, qty=60, reserved=10)
    movements = [
        ("receive", None, first, 100, "2026-01-01T08:00:00Z"),
        ("move", first, None, -40, "2026-01-02T08:00:00Z"),
        ("move", None, second, 40, "2026-01-02T08:00:00Z"),
        ("pick", second, None, -10, "2026-01-03T08:00:00Z"),
        ("ship", None, None, -10, "2026-01-03T09:00:00Z"),
    ]
    for kind, from_id, to_id, qty, at in movements:
        conn.execute(
            "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
            "qty_units, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, lot_id, from_id, to_id, qty, at),
        )
    conn.commit()
    result = interchange_feed.stock_changes(conn, since="2026-01-02")
    assert result["shipped_units"] == 10
    by_location = {change["location_code"]: change for change in result["changes"]}
    assert by_location["A-01"]["net_delta"] == -40
    assert by_location["A-02"]["net_delta"] == 30
    assert by_location["A-02"]["by_kind"] == {"move": 40, "pick": -10}
    assert by_location["A-02"]["current_qty_units"] == 60
    assert by_location["A-02"]["current_reserved_units"] == 10
    with pytest.raises(ValidationError):
        interchange_feed.stock_changes(conn, since="not-a-date")


def test_fixed_width_shipment_empty_period_round_trip(conn: sqlite3.Connection) -> None:
    text = interchange_feed.export_shipments_fixed_width(
        conn, period_start="2026-01-01", period_end="2026-01-31"
    )
    lines = text.splitlines()
    assert len(lines) == 2
    assert all(len(line) == interchange_feed.SHIPMENT_RECORD_LENGTH == 104 for line in lines)
    parsed = interchange_feed.parse_shipments_fixed_width(text)
    assert parsed["record_count"] == 0
    assert parsed["total_qty_units"] == 0
    assert parsed["period_start"] == "2026-01-01"
    with pytest.raises(ValidationError, match="before period start"):
        interchange_feed.export_shipments_fixed_width(
            conn, period_start="2026-01-31", period_end="2026-01-01"
        )


def _shipment_file(detail_qty: int = 5, trailer_count: int = 1, trailer_total: int = 5) -> str:
    header = ("HD" + "20260115" + "20260101" + "20260131").ljust(104)
    detail = (
        "SH"
        + "ORD-1".ljust(20)
        + "ACME".ljust(15)
        + "PEAS".ljust(20)
        + "LOT-1".ljust(20)
        + f"{detail_qty:010d}"
        + "20260110"
        + " " * 8
    ).ljust(104)
    trailer = f"TR{trailer_count:010d}{trailer_total:012d}".ljust(104)
    return "\n".join([header, detail, trailer]) + "\n"


def test_fixed_width_shipment_parser_fields_and_blank_expiry() -> None:
    parsed = interchange_feed.parse_shipments_fixed_width(_shipment_file())
    shipment = parsed["shipments"][0]
    assert shipment == {
        "order_reference": "ORD-1",
        "customer_code": "ACME",
        "sku": "PEAS",
        "lot_code": "LOT-1",
        "qty_units": 5,
        "ship_date": "2026-01-10",
        "expiry_date": "",
    }


def test_fixed_width_shipment_parser_rejects_control_total_mismatches() -> None:
    with pytest.raises(ValidationError, match="detail records"):
        interchange_feed.parse_shipments_fixed_width(_shipment_file(trailer_count=2))
    with pytest.raises(ValidationError, match="does not match"):
        interchange_feed.parse_shipments_fixed_width(_shipment_file(trailer_total=6))
    with pytest.raises(ValidationError, match="at least a header"):
        interchange_feed.parse_shipments_fixed_width("HD only\n")
    short = _shipment_file().replace("ORD-1", "ORD-1", 1)[:-10] + "\n"
    with pytest.raises(ValidationError, match="characters"):
        interchange_feed.parse_shipments_fixed_width(short)


def test_fixed_width_shipment_export_rejects_overlong_codes(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, "A-VERY-LONG-CUSTOMER-CODE", now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    chamber_id = seed_chamber(conn)
    location_id = seed_location(conn, chamber_id, "A-01")
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, 'ORD-1', 'shipped', '2026-01-10T10:00:00Z', ?)",
        (customer_id, NOW),
    )
    order_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, 5)",
        (order_id, product_id),
    )
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, status, "
        "created_at) VALUES (?, ?, ?, 5, 'shipped', ?)",
        (int(cursor.lastrowid or 0), lot_id, location_id, NOW),
    )
    conn.commit()
    with pytest.raises(ValidationError, match="fixed-width shipment field holds 15"):
        interchange_feed.export_shipments_fixed_width(
            conn, period_start="2026-01-01", period_end="2026-01-31"
        )
