"""Interchange behavior: snapshots, order feeds, labels, shipment files."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import interchange
from frostline.errors import NotFoundError, ValidationError


def seed_warehouse(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, status, created_at) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000, 'active',
             '2026-01-01T00:00:00Z'),
            (2, 'CH1', 'Chiller 1', 'chiller', 0, 5000, 2000, 'maintenance',
             '2026-01-02T00:00:00Z');
        INSERT INTO locations (id, chamber_id, code, aisle, rack, level, position,
            kind, capacity_units, status, created_at) VALUES
            (1, 1, 'FZ1-A01', 'A', '01', '1', '', 'pallet', 100, 'active',
             '2026-01-01T00:00:00Z'),
            (2, 1, 'FZ1-A02', 'A', '01', '2', '', 'pallet', 0, 'active',
             '2026-01-01T00:00:00Z'),
            (3, 1, 'FZ1-Q01', 'Q', '01', '1', '', 'quarantine', 20, 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, email, phone, billing_terms_days,
            credit_limit_cents, status, created_at) VALUES
            (1, 'ACME', 'Acme Foods', 'ops@acme.example', '+1 555', 14, 500000,
             'active', '2026-01-01T00:00:00Z'),
            (2, 'BETA', 'Beta Retail', '', '', 30, 0, 'suspended',
             '2026-01-03T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
            allowed_chamber_kinds, shelf_life_days, weight_grams, status,
            created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 'freezer', 365, 10000,
             'active', '2026-01-01T00:00:00Z'),
            (2, 1, 'CORN', 'Sweet corn', 'case', 'frozen', 'freezer', 300, 9000,
             'discontinued', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, status,
            created_at) VALUES
            (1, 1, 'LOT-1', '2027-06-01', '2026-01-05T08:00:00Z', 'available',
             '2026-01-05T08:00:00Z'),
            (2, 1, 'LOT-2', '2027-01-15', '2026-01-06T08:00:00Z', 'quarantine',
             '2026-01-06T08:00:00Z');
        INSERT INTO stock (id, lot_id, location_id, qty_units, reserved_units,
            updated_at) VALUES
            (1, 1, 1, 40, 5, '2026-01-05T09:00:00Z'),
            (2, 1, 2, 10, 0, '2026-01-05T09:30:00Z'),
            (3, 2, 3, 7, 0, '2026-01-06T09:00:00Z');
        INSERT INTO receipts (id, customer_id, reference, status, created_at) VALUES
            (1, 1, 'RCV-1', 'completed', '2026-01-05T07:00:00Z');
        INSERT INTO receipt_lines (id, receipt_id, product_id, lot_code, expiry_date,
            expected_qty, received_qty, damaged_qty, location_id) VALUES
            (1, 1, 1, 'LOT-1', '2027-06-01', 50, 50, 0, 1);
        """
    )
    conn.commit()


def strip_volatile(snapshot: dict) -> dict:
    return {
        entity: snapshot[entity]
        for entity in ("chambers", "locations", "customers", "products", "lots", "stock")
    }


# -- snapshot ---------------------------------------------------------------


def test_snapshot_round_trip_is_lossless(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["format"] == "frostline-snapshot"
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["stock"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True
        assert summary["errors"] == []
        assert summary["counts"]["customers"]["created"] == 2
        assert summary["counts"]["stock"]["created"] == 3
        again = interchange.export_snapshot(fresh)
        assert strip_volatile(again) == strip_volatile(snapshot)
        # The ledger explains imported balances.
        movements = fresh.execute(
            "SELECT kind, qty_units, reference FROM movements ORDER BY id"
        ).fetchall()
        assert [(m["kind"], m["qty_units"], m["reference"]) for m in movements] == [
            ("opening", 40, "SNAPSHOT-IMPORT"),
            ("opening", 10, "SNAPSHOT-IMPORT"),
            ("opening", 7, "SNAPSHOT-IMPORT"),
        ]
        audit = fresh.execute(
            "SELECT actor, action FROM audit_log WHERE action = 'import.snapshot'"
        ).fetchone()
        assert audit["actor"] == "sam"
    finally:
        fresh.close()


def test_snapshot_stock_refused_when_chamber_kinds_unstated(
    conn: sqlite3.Connection,
) -> None:
    # A product whose allowed chamber kinds were never stated is
    # refused at putaway, and snapshot stock placement obeys the
    # same rule: the import applies nothing rather than guessing.
    seed_warehouse(conn)
    conn.execute("UPDATE products SET allowed_chamber_kinds = NULL")
    conn.commit()
    snapshot = interchange.export_snapshot(conn)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot)
        assert summary["applied"] is False
        assert any(
            "no operator-stated allowed chamber kinds" in error["error"]
            for error in summary["errors"]
        )
        assert fresh.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 0
    finally:
        fresh.close()


def test_snapshot_skip_update_fail_policies(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    snapshot = interchange.export_snapshot(conn)
    snapshot["customers"][0]["name"] = "Acme Renamed"
    snapshot["stock"][0]["qty_units"] = 45

    skipped = interchange.import_snapshot(conn, snapshot, on_conflict="skip")
    assert skipped["applied"] is True
    assert skipped["counts"]["customers"]["skipped"] == 2
    name = conn.execute("SELECT name FROM customers WHERE code = 'ACME'").fetchone()[0]
    assert name == "Acme Foods"

    updated = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert updated["counts"]["customers"]["updated"] == 2
    name = conn.execute("SELECT name FROM customers WHERE code = 'ACME'").fetchone()[0]
    assert name == "Acme Renamed"
    qty = conn.execute("SELECT qty_units FROM stock WHERE id = 1").fetchone()[0]
    assert qty == 45
    adjust = conn.execute("SELECT qty_units FROM movements WHERE kind = 'adjust'").fetchone()
    assert adjust["qty_units"] == 5

    failed = interchange.import_snapshot(conn, snapshot, on_conflict="fail")
    assert failed["applied"] is False
    assert failed["errors"]
    assert all(error["error"] == "already exists" for error in failed["errors"])


def test_snapshot_dry_run_and_invalid_rows_apply_nothing(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    snapshot = interchange.export_snapshot(conn)
    fresh = db_module.connect(":memory:")
    try:
        dry = interchange.import_snapshot(fresh, snapshot, dry_run=True)
        assert dry["applied"] is False
        assert dry["counts"]["customers"]["created"] == 2
        assert fresh.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0

        snapshot["locations"].append(
            {"code": "NOWHERE-1", "chamber_code": "NOPE", "kind": "pallet"}
        )
        snapshot["counts"]["locations"] += 1
        bad = interchange.import_snapshot(fresh, snapshot)
        assert bad["applied"] is False
        assert any("NOPE" in error["error"] for error in bad["errors"])
        assert fresh.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0
    finally:
        fresh.close()


def test_snapshot_rejects_wrong_format_and_version(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="format"):
        interchange.import_snapshot(conn, {"format": "other", "schema_version": 1})
    with pytest.raises(ValidationError, match="schema_version"):
        interchange.import_snapshot(conn, {"format": "frostline-snapshot", "schema_version": 99})
    with pytest.raises(ValidationError, match="on_conflict"):
        interchange.import_snapshot(
            conn,
            {"format": "frostline-snapshot", "schema_version": 1},
            on_conflict="merge",
        )


def test_snapshot_file_round_trip(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_warehouse(conn)
    target = tmp_path / "snap" / "warehouse.json"
    summary = interchange.export_snapshot_file(conn, target, actor="sam")
    assert summary["counts"]["lots"] == 2
    assert json.loads(target.read_text(encoding="utf-8"))["format"] == "frostline-snapshot"

    fresh = db_module.connect(":memory:")
    try:
        imported = interchange.import_snapshot_file(fresh, target)
        assert imported["applied"] is True
        assert imported["path"] == str(target)
    finally:
        fresh.close()
    with pytest.raises(ValidationError, match="not found"):
        interchange.import_snapshot_file(conn, tmp_path / "missing.json")


# -- order import -------------------------------------------------------------


def test_import_orders_json_creates_drafts(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    feed = json.dumps(
        {
            "orders": [
                {
                    "reference": "WEB-1",
                    "customer_code": "ACME",
                    "requested_ship_at": "2026-02-01T06:00:00Z",
                    "carrier": "ColdHaul",
                    "priority": 5,
                    "lines": [{"sku": "PEAS", "qty": 10}, {"sku": "PEAS", "qty": 2}],
                },
                {
                    "reference": "WEB-2",
                    "customer_code": "ACME",
                    "lines": [{"sku": "PEAS", "qty": 3}],
                },
            ]
        }
    )
    summary = interchange.import_orders(conn, feed, actor="feed")
    assert summary["created"] == ["WEB-1", "WEB-2"]
    assert summary["errors"] == []
    row = conn.execute(
        "SELECT status, carrier, priority FROM orders WHERE reference = 'WEB-1'"
    ).fetchone()
    assert tuple(row) == ("draft", "ColdHaul", 5)
    line = conn.execute(
        "SELECT qty_ordered FROM order_lines ol JOIN orders o ON o.id = ol.order_id "
        "WHERE o.reference = 'WEB-1'"
    ).fetchone()
    assert line["qty_ordered"] == 12  # duplicate SKUs merged by the orders service


def test_import_orders_csv_groups_lines(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    feed = (
        "reference,customer_code,sku,qty,carrier\n"
        "EDI-1,ACME,PEAS,10,ColdHaul\n"
        "EDI-1,ACME,PEAS,5,ColdHaul\n"
        "EDI-2,ACME,PEAS,1,\n"
    )
    summary = interchange.import_orders(conn, feed, feed_format="csv")
    assert summary["created"] == ["EDI-1", "EDI-2"]
    assert summary["total_orders"] == 2


def test_import_orders_per_order_atomicity_and_duplicates(
    conn: sqlite3.Connection,
) -> None:
    seed_warehouse(conn)
    feed = json.dumps(
        [
            {"reference": "OK-1", "customer_code": "ACME", "lines": [{"sku": "PEAS", "qty": 1}]},
            {"reference": "BAD-1", "customer_code": "ACME", "lines": [{"sku": "NOPE", "qty": 1}]},
            {"reference": "OK-2", "customer_code": "ACME", "lines": [{"sku": "PEAS", "qty": 2}]},
        ]
    )
    summary = interchange.import_orders(conn, feed)
    assert summary["created"] == ["OK-1", "OK-2"]
    assert [error["reference"] for error in summary["errors"]] == ["BAD-1"]
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2

    again = interchange.import_orders(conn, feed)
    assert again["created"] == []
    assert len(again["errors"]) == 3  # two duplicates + the bad SKU

    skipped = interchange.import_orders(conn, feed, on_duplicate="skip")
    assert skipped["skipped"] == ["OK-1", "OK-2"]
    assert [error["reference"] for error in skipped["errors"]] == ["BAD-1"]
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2


def test_import_orders_dry_run_validates_only(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    feed = json.dumps(
        [
            {"reference": "DRY-1", "customer_code": "ACME", "lines": [{"sku": "PEAS", "qty": 1}]},
            {"reference": "DRY-2", "customer_code": "GHOST", "lines": [{"sku": "PEAS", "qty": 1}]},
        ]
    )
    summary = interchange.import_orders(conn, feed, dry_run=True)
    assert summary["created"] == ["DRY-1"]
    assert [error["reference"] for error in summary["errors"]] == ["DRY-2"]
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_import_orders_rejects_bad_feeds(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    with pytest.raises(ValidationError, match="not valid JSON"):
        interchange.import_orders(conn, "{nope")
    with pytest.raises(ValidationError, match="header"):
        interchange.import_orders(conn, "ref,sku\nX,PEAS\n", feed_format="csv")
    summary = interchange.import_orders(
        conn, json.dumps([{"reference": "X-1", "customer_code": "ACME", "lines": []}])
    )
    assert summary["created"] == []
    assert "non-empty" in summary["errors"][0]["error"]


# -- labels -------------------------------------------------------------------


def test_code39_checksum_and_encoding() -> None:
    # Values: C=12 O=24 D=13 E=14 3=3 9=9 -> 75 mod 43 = 32 -> 'W'
    assert interchange.code39_checksum("CODE39") == "W"
    encoded = interchange.code39_encode("CODE39")
    assert encoded["human_readable"] == "*CODE39W*"
    assert encoded["check_character"] == "W"
    assert "█" in encoded["barcode"]
    no_check = interchange.code39_encode("A1", checksum=False)
    assert no_check["human_readable"] == "*A1*"
    with pytest.raises(ValidationError, match="Code 39"):
        interchange.code39_encode("lower_case!")
    assert interchange.sanitize_label_code("fz1_a01/b") == "FZ1-A01/B"


def test_lot_and_location_labels(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    label = interchange.lot_label(
        conn, customer_code="acme", sku="peas", lot_code="lot-1", location_code="fz1-a01"
    )
    assert label["qty_units"] == 40
    assert label["reserved_units"] == 5
    assert "LOT LOT-1" in label["text"]
    assert "EXP 2027-06-01" in label["text"]
    assert label["code"] == "ACME-PEAS-LOT-1"

    total = interchange.lot_label(conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1")
    assert total["qty_units"] == 50

    location = interchange.location_label(conn, location_code="FZ1-A02")
    assert "CAPACITY UNLIMITED" in location["text"]
    assert location["held_units"] == 10
    with pytest.raises(NotFoundError):
        interchange.location_label(conn, location_code="NOPE")
    with pytest.raises(NotFoundError):
        interchange.lot_label(conn, customer_code="ACME", sku="PEAS", lot_code="NOPE")


def test_label_sheets(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    by_receipt = interchange.label_sheet(conn, receipt_reference="RCV-1")
    assert by_receipt["label_count"] == 1
    assert "LOT LOT-1" in by_receipt["text"]

    by_prefix = interchange.label_sheet(conn, location_prefix="FZ1-A", columns=1, rows_per_page=1)
    assert by_prefix["label_count"] == 2
    assert "\f" in by_prefix["text"]  # one label per page -> a page break between them
    by_chamber = interchange.label_sheet(conn, chamber_code="FZ1", columns=3)
    assert by_chamber["label_count"] == 3
    with pytest.raises(ValidationError, match="exactly one"):
        interchange.label_sheet(conn)
    with pytest.raises(NotFoundError):
        interchange.label_sheet(conn, chamber_code="NOPE")


# -- feeds --------------------------------------------------------------------


def test_audit_feed_jsonl_filters(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    interchange.import_orders(
        conn,
        json.dumps(
            [{"reference": "F-1", "customer_code": "ACME", "lines": [{"sku": "PEAS", "qty": 1}]}]
        ),
        actor="feed-bot",
    )
    events = interchange.audit_feed(conn, entity="order")
    assert events
    assert all(event["entity"] == "order" for event in events)
    assert any(isinstance(event["detail"], dict) for event in events)
    text = interchange.audit_feed_jsonl(conn, actor="feed-bot")
    lines = [json.loads(line) for line in text.splitlines()]
    assert lines and all(event["actor"] == "feed-bot" for event in lines)
    assert interchange.audit_feed(conn, since="2999-01-01") == []


def test_stock_changes_aggregation(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    conn.executescript(
        """
        INSERT INTO movements (kind, lot_id, from_location_id, to_location_id,
            qty_units, reference, actor, created_at) VALUES
            ('receive', 1, NULL, 1, 40, 'RCV-1', 'sam', '2026-01-05T09:00:00Z'),
            ('move', 1, 1, 2, -10, 'MV-1', 'sam', '2026-01-06T09:00:00Z'),
            ('move', 1, 1, 2, 10, 'MV-1', 'sam', '2026-01-06T09:00:00Z'),
            ('pick', 1, 1, NULL, -5, 'ORD-1', 'sam', '2026-01-07T09:00:00Z'),
            ('ship', 1, NULL, NULL, -5, 'ORD-1', 'sam', '2026-01-07T10:00:00Z');
        """
    )
    conn.commit()
    result = interchange.stock_changes(conn, since="2026-01-06")
    assert result["shipped_units"] == 5
    by_location = {change["location_code"]: change for change in result["changes"]}
    assert by_location["FZ1-A01"]["net_delta"] == -15
    assert by_location["FZ1-A01"]["by_kind"] == {"move": -10, "pick": -5}
    assert by_location["FZ1-A01"]["current_qty_units"] == 40
    assert by_location["FZ1-A02"]["net_delta"] == 10


def seed_shipment(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    conn.executescript(
        """
        INSERT INTO orders (id, customer_id, reference, status, shipped_at, created_at)
            VALUES (1, 1, 'ORD-9', 'shipped', '2026-01-10T12:00:00Z',
                    '2026-01-09T00:00:00Z');
        INSERT INTO order_lines (id, order_id, product_id, qty_ordered, qty_picked,
            qty_shipped) VALUES (1, 1, 1, 15, 15, 15);
        INSERT INTO allocations (id, order_line_id, lot_id, location_id, qty_units,
            status, created_at) VALUES
            (1, 1, 1, 1, 10, 'shipped', '2026-01-09T01:00:00Z'),
            (2, 1, 1, 2, 5, 'shipped', '2026-01-09T01:00:00Z');
        """
    )
    conn.commit()


def test_fixed_width_shipment_round_trip(conn: sqlite3.Connection) -> None:
    seed_shipment(conn)
    text = interchange.export_shipments_fixed_width(
        conn, period_start="2026-01-01", period_end="2026-01-31"
    )
    lines = text.rstrip("\n").split("\n")
    assert len(lines) == 3  # header, one aggregated detail, trailer
    assert all(len(line) == interchange.SHIPMENT_RECORD_LENGTH == 104 for line in lines)
    # Former names stay only as compatibility aliases for the same layout.
    assert interchange.export_shipments_edi is interchange.export_shipments_fixed_width
    assert interchange.parse_shipments_edi is interchange.parse_shipments_fixed_width
    assert interchange.EDI_RECORD_LENGTH == interchange.SHIPMENT_RECORD_LENGTH
    parsed = interchange.parse_shipments_fixed_width(text)
    assert parsed["format"] == "fixed-width shipment file (Frostline layout)"
    assert parsed["record_count"] == 1
    assert parsed["total_qty_units"] == 15
    assert parsed["shipments"] == [
        {
            "order_reference": "ORD-9",
            "customer_code": "ACME",
            "sku": "PEAS",
            "lot_code": "LOT-1",
            "qty_units": 15,
            "ship_date": "2026-01-10",
            "expiry_date": "2027-06-01",
        }
    ]
    empty = interchange.export_shipments_fixed_width(
        conn, period_start="2026-03-01", period_end="2026-03-31"
    )
    assert interchange.parse_shipments_fixed_width(empty)["record_count"] == 0


def test_fixed_width_shipment_parser_rejects_corruption(conn: sqlite3.Connection) -> None:
    seed_shipment(conn)
    text = interchange.export_shipments_fixed_width(
        conn, period_start="2026-01-01", period_end="2026-01-31"
    )
    lines = text.rstrip("\n").split("\n")
    with pytest.raises(ValidationError, match="characters"):
        interchange.parse_shipments_fixed_width("\n".join([lines[0], lines[1][:-1], lines[2]]))
    bad_total = lines[2][:12] + "000000000099" + lines[2][24:]
    with pytest.raises(ValidationError, match="total quantity"):
        interchange.parse_shipments_fixed_width("\n".join([lines[0], lines[1], bad_total]))
    with pytest.raises(ValidationError, match="header"):
        interchange.parse_shipments_fixed_width("\n".join([lines[1], lines[2]]))
    with pytest.raises(ValidationError, match="before period start"):
        interchange.export_shipments_fixed_width(
            conn, period_start="2026-02-01", period_end="2026-01-01"
        )
