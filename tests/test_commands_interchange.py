"""CLI surface for snapshot/label/feed commands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline.cli import main


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, created_at) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000,
             '2026-01-01T00:00:00Z');
        INSERT INTO locations (id, chamber_id, code, aisle, rack, level, capacity_units,
            created_at) VALUES
            (1, 1, 'FZ1-A01', 'A', '01', '1', 100, '2026-01-01T00:00:00Z'),
            (2, 1, 'FZ1-A02', 'A', '01', '2', 100, '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, created_at) VALUES
            (1, 'ACME', 'Acme Foods', '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, allowed_chamber_kinds,
            created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'freezer', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, created_at) VALUES
            (1, 1, 'LOT-1', '2027-06-01', '2026-01-01T00:00:00Z');
        INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at)
            VALUES (1, 1, 40, 5, '2026-01-05T09:00:00Z');
        INSERT INTO orders (id, customer_id, reference, status, shipped_at, created_at)
            VALUES (1, 1, 'ORD-9', 'shipped', '2026-01-10T12:00:00Z',
                    '2026-01-09T00:00:00Z');
        INSERT INTO order_lines (id, order_id, product_id, qty_ordered, qty_picked,
            qty_shipped) VALUES (1, 1, 1, 15, 15, 15);
        INSERT INTO allocations (id, order_line_id, lot_id, location_id, qty_units,
            status, created_at) VALUES
            (1, 1, 1, 1, 15, 'shipped', '2026-01-09T01:00:00Z');
        INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, qty_units,
            reference, actor, created_at) VALUES
            ('receive', 1, NULL, 1, 40, 'RCV-1', 'sam', '2026-01-05T09:00:00Z');
        INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at)
            VALUES ('sam', 'chamber.create', 'chamber', 'FZ1', '{"code":"FZ1"}',
                    '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()
    return path


def test_snapshot_export_import_cli(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "snapshot.json"
    assert run(db_path, "snapshot", "export", "--out", str(target), "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["counts"]["customers"] == 1

    fresh = tmp_path / "fresh.db"
    assert main(["--db", str(fresh), "snapshot", "import", str(target), "--json"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["applied"] is True
    assert imported["counts"]["stock"]["created"] == 1

    # Re-import with fail policy exits nonzero and applies nothing.
    assert (
        main(["--db", str(fresh), "snapshot", "import", str(target), "--on-conflict", "fail"]) == 1
    )
    assert "already exists" in capsys.readouterr().out


def test_snapshot_export_stdout(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "snapshot", "export") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["format"] == "frostline-snapshot"
    assert payload["customers"][0]["code"] == "ACME"


def test_label_commands(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "label", "lot", "ACME", "PEAS", "LOT-1") == 0
    out = capsys.readouterr().out
    assert "LOT LOT-1" in out
    assert "█" in out

    assert run(db_path, "label", "location", "FZ1-A01", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["location_code"] == "FZ1-A01"
    assert payload["held_units"] == 40

    assert run(db_path, "label", "sheet", "--chamber", "FZ1", "--columns", "2") == 0
    sheet = capsys.readouterr().out
    assert "FZ1-A01" in sheet
    assert "FZ1-A02" in sheet


def test_feed_orders_cli(db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    feed = tmp_path / "orders.csv"
    feed.write_text(
        "reference,customer_code,sku,qty\nWEB-1,ACME,PEAS,10\nWEB-2,ACME,NOPE,1\n",
        encoding="utf-8",
    )
    assert run(db_path, "feed", "orders", str(feed)) == 1
    out = capsys.readouterr().out
    assert "created 1 order(s): WEB-1" in out
    assert "error: WEB-2" in out

    assert run(db_path, "feed", "orders", str(feed), "--skip-duplicates", "--json") == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] == ["WEB-1"]


def test_feed_audit_and_stock_changes(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "feed", "audit") == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["action"] == "chamber.create"
    assert lines[0]["detail"] == {"code": "FZ1"}

    assert run(db_path, "feed", "stock-changes", "2026-01-01", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["changes"][0]["net_delta"] == 40
    assert payload["changes"][0]["location_code"] == "FZ1-A01"


def test_feed_shipments_fixed_width_cli(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "shipments.txt"
    assert (
        run(
            db_path,
            "feed",
            "shipments",
            "--from",
            "2026-01-01",
            "--to",
            "2026-01-31",
            "--out",
            str(target),
            "--json",
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["format"] == "fixed-width shipment file (Frostline layout)"
    assert summary["records"] == 1

    assert run(db_path, "feed", "shipments-parse", str(target), "--json") == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["format"] == "fixed-width shipment file (Frostline layout)"
    assert parsed["total_qty_units"] == 15
    assert parsed["shipments"][0]["order_reference"] == "ORD-9"

    assert (
        run(db_path, "feed", "shipments", "--from", "2026-01-01", "--to", "2026-01-31", "--json")
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["format"] == "fixed-width shipment file (Frostline layout)"
    assert payload["fixed_width_shipments"].startswith("HD")
    assert "edi" not in payload

    assert run(db_path, "feed", "shipments", "--from", "2026-01-01", "--to", "2026-01-31") == 0
    shipment_file = capsys.readouterr().out
    assert shipment_file.startswith("HD")
    assert "\nSH" in shipment_file
