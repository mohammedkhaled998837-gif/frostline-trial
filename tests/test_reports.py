"""Report read models against a small but complete seeded warehouse."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from frostline import reports
from frostline.errors import NotFoundError, ValidationError

TODAY = date(2026, 12, 26)
NOW = "2026-12-26T06:00:00Z"


def seed(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, status, created_at) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000,
             'active', '2026-01-01T00:00:00Z'),
            (2, 'CH1', 'Chiller 1', 'chiller', 0, 5000, 2000,
             'active', '2026-01-01T00:00:00Z'),
            (3, 'OLD', 'Old room', 'ambient', 10000, 25000, 18000,
             'decommissioned', '2026-01-01T00:00:00Z');
        INSERT INTO sensors (id, chamber_id, code, calibration_due_at, status, created_at) VALUES
            (1, 1, 'FZ1-S1', '2026-12-01', 'active', '2026-01-01T00:00:00Z'),
            (2, 2, 'CH1-S1', '', 'faulty', '2026-01-01T00:00:00Z');
        INSERT INTO excursions (id, chamber_id, sensor_id, started_at, ended_at, peak_milli,
            direction, severity, status) VALUES
            (1, 1, 1, '2026-12-25T00:30:00Z', '2026-12-25T02:30:00Z',
             -10000, 'above', 'critical', 'acknowledged'),
            (2, 2, 2, '2026-12-20T00:00:00Z', '2026-12-20T01:00:00Z',
             7000, 'above', 'minor', 'resolved');
        INSERT INTO locations (id, chamber_id, code, kind, capacity_units,
            status, created_at) VALUES
            (1, 1, 'FZ1-A01', 'pallet', 100, 'active', '2026-01-01T00:00:00Z'),
            (2, 1, 'FZ1-BULK', 'bulk', 0, 'active', '2026-01-01T00:00:00Z'),
            (3, 2, 'CH1-A01', 'pallet', 50, 'active', '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, status, created_at) VALUES
            (1, 'ACME', 'Acme Foods', 'active', '2026-01-01T00:00:00Z'),
            (2, 'BETA', 'Beta Dairy', 'suspended', '2026-01-01T00:00:00Z'),
            (3, 'GONE', 'Gone Ltd', 'closed', '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, temp_class,
            weight_grams, created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'frozen', 2000, '2026-01-01T00:00:00Z'),
            (2, 2, 'MILK', 'Milk', 'chilled', 500, '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, status, created_at) VALUES
            (1, 1, 'LOT1', '2027-01-10', 'available', '2026-01-01T00:00:00Z'),
            (2, 1, 'LOT2', '2026-12-20', 'available', '2026-01-01T00:00:00Z'),
            (3, 2, 'LOT3', '2027-06-01', 'available', '2026-01-01T00:00:00Z');
        INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) VALUES
            (1, 1, 40, 10, '2026-12-26T00:00:00Z'),
            (1, 2, 10, 0, '2026-12-26T00:00:00Z'),
            (2, 1, 5, 0, '2026-12-26T00:00:00Z'),
            (3, 3, 20, 5, '2026-12-26T00:00:00Z');
        INSERT INTO orders (id, customer_id, reference, status, created_at) VALUES
            (1, 1, 'ORD1', 'picking', '2026-12-26T00:00:00Z'),
            (2, 1, 'ORD2', 'shipped', '2026-12-20T00:00:00Z'),
            (3, 2, 'ORD3', 'draft', '2026-12-26T00:00:00Z');
        INSERT INTO receipts (id, customer_id, reference, status, expected_at,
            dock_door, created_at) VALUES
            (1, 1, 'REC1', 'expected', '2026-12-26T08:00:00Z', 'D3', '2026-12-25T00:00:00Z'),
            (2, 1, 'REC2', 'completed', '2026-12-25T08:00:00Z', 'D1', '2026-12-24T00:00:00Z');
        INSERT INTO invoices (id, customer_id, number, status, subtotal_cents, tax_cents,
            total_cents, paid_cents, created_at) VALUES
            (1, 1, 'INV1', 'issued', 10000, 0, 10000, 2500, '2026-12-01T00:00:00Z'),
            (2, 1, 'INV2', 'overdue', 5000, 0, 5000, 0, '2026-11-01T00:00:00Z'),
            (3, 2, 'INV3', 'paid', 700, 0, 700, 700, '2026-11-01T00:00:00Z');
        INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) VALUES
            (1, '2026-12-25T00:00:00Z', -21000, 'probe'),
            (1, '2026-12-25T01:00:00Z', -10000, 'probe'),
            (1, '2026-12-25T02:00:00Z', -20000, 'probe'),
            (2, '2026-12-25T01:00:00Z', 3000, 'probe');
        INSERT INTO movements (kind, lot_id, to_location_id, qty_units, created_at) VALUES
            ('receive', 1, 1, 100, '2026-12-24T10:00:00Z'),
            ('pick', 1, NULL, -30, '2026-12-25T10:00:00Z'),
            ('ship', 1, NULL, 20, '2026-12-25T12:00:00Z'),
            ('receive', 3, 3, 10, '2026-12-26T07:00:00Z');
        INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES
            ('sam', 'chamber.create', 'chamber', '1', '', '2026-12-25T09:00:00Z'),
            ('lee', 'order.pick', 'order', '1', '', '2026-12-26T09:00:00Z');
        """
    )
    conn.commit()


def test_dashboard_summarizes_site(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.dashboard(conn, today=TODAY)
    assert result["chambers_by_status"] == {"active": 2, "maintenance": 0, "decommissioned": 1}
    assert result["unresolved_excursions"] == 1
    assert result["critical_excursions"] == 1
    assert result["faulty_sensors"] == 1
    assert result["calibration_overdue_sensors"] == 1
    assert result["capacity_units"] == 150
    assert result["used_capacity_units"] == 65
    assert result["occupancy_percent"] == 43.33
    assert result["units_on_hand"] == 75
    assert result["units_reserved"] == 15
    assert result["units_available"] == 60
    assert result["lots_expiring_30d"] == 1
    assert result["units_expiring_30d"] == 50
    assert result["expired_lots_with_stock"] == 1
    assert result["expired_units_with_stock"] == 5
    assert result["open_orders"] == 2
    assert [r["reference"] for r in result["receipts_expected_today"]] == ["REC1"]
    assert result["unpaid_invoices"] == 2
    assert result["unpaid_total_cents"] == 12500
    assert result["unpaid_total"] == "USD 125.00"
    assert result["overdue_total_cents"] == 5000


def test_dashboard_overdue_before_sweep_marks_it(conn: sqlite3.Connection) -> None:
    seed(conn)
    conn.execute(
        "INSERT INTO invoices (id, customer_id, number, status, issued_at, due_at, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) VALUES "
        "(4, 1, 'INV4', 'issued', '2026-11-20T00:00:00Z', '2026-12-20', "
        "4000, 0, 4000, 1000, '2026-11-20T00:00:00Z'), "
        "(5, 1, 'INV5', 'issued', '2026-12-20T00:00:00Z', '2027-01-19', "
        "9000, 0, 9000, 0, '2026-12-20T00:00:00Z')"
    )
    conn.commit()
    # INV2 (marked overdue, 5000) plus INV4 (past due, unmarked,
    # 3000 balance); INV5 is not due yet and stays out.
    result = reports.dashboard(conn, today=TODAY)
    assert result["overdue_total_cents"] == 8000


def test_dashboard_empty_database(conn: sqlite3.Connection) -> None:
    result = reports.dashboard(conn, today=TODAY)
    assert result["occupancy_percent"] is None
    assert result["units_on_hand"] == 0
    assert result["receipts_expected_today"] == []


def test_occupancy_by_chamber_separates_uncapacitated(conn: sqlite3.Connection) -> None:
    seed(conn)
    rows = {row["chamber_code"]: row for row in reports.occupancy_by_chamber(conn)}
    assert rows["FZ1"]["capacity_units"] == 100
    assert rows["FZ1"]["used_capacity_units"] == 45
    assert rows["FZ1"]["used_uncapacitated_units"] == 10
    assert rows["FZ1"]["free_capacity_units"] == 55
    assert rows["FZ1"]["utilization_percent"] == 45.0
    assert rows["CH1"]["utilization_percent"] == 40.0
    assert rows["OLD"]["locations"] == 0
    assert rows["OLD"]["utilization_percent"] is None


def test_inventory_valuation_groups(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.inventory_valuation(conn)
    by_customer = {row["customer_code"]: row for row in result["by_customer"]}
    assert by_customer["ACME"]["units_on_hand"] == 55
    assert by_customer["ACME"]["weight_grams"] == 110000
    assert by_customer["ACME"]["weight_kg"] == 110.0
    assert by_customer["BETA"]["units_available"] == 15
    by_class = {row["temp_class"]: row for row in result["by_temp_class"]}
    assert by_class["frozen"]["units_on_hand"] == 55
    assert by_class["chilled"]["units_on_hand"] == 20
    by_chamber = {row["chamber_code"]: row for row in result["by_chamber"]}
    assert by_chamber["FZ1"]["units_on_hand"] == 55
    assert by_chamber["CH1"]["lots"] == 1


def test_temperature_compliance_window(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.temperature_compliance(conn, start="2026-12-25", end="2026-12-25")
    chambers = {row["chamber_code"]: row for row in result["chambers"]}
    assert chambers["FZ1"]["readings"] == 3
    assert chambers["FZ1"]["out_of_range_readings"] == 1
    assert chambers["FZ1"]["compliance_percent"] == 66.67
    assert chambers["FZ1"]["excursions"] == 1
    assert chambers["FZ1"]["excursion_minutes"] == 120
    assert chambers["FZ1"]["min_temp_milli"] == -21000
    assert chambers["CH1"]["compliance_percent"] == 100.0
    assert chambers["OLD"]["readings"] == 0
    assert chambers["OLD"]["compliance_percent"] is None


def test_temperature_compliance_rejects_bad_window(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        reports.temperature_compliance(conn, start="2026-12-26", end="2026-12-25")


def test_throughput_per_day_with_signed_movements(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.throughput(conn, start="2026-12-24", end="2026-12-26")
    assert result["days"] == [
        {"date": "2026-12-24", "received": 100, "picked": 0, "shipped": 0},
        {"date": "2026-12-25", "received": 0, "picked": 30, "shipped": 20},
        {"date": "2026-12-26", "received": 10, "picked": 0, "shipped": 0},
    ]
    assert result["totals"] == {"received": 110, "picked": 30, "shipped": 20}


def test_throughput_validates_range(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        reports.throughput(conn, start="2026-12-26", end="2026-12-24")
    with pytest.raises(ValidationError, match="366"):
        reports.throughput(conn, start="2025-01-01", end="2026-12-26")


def test_customer_statement(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.customer_statement(conn, customer_code="acme")
    (statement,) = result["statements"]
    assert statement["customer_code"] == "ACME"
    assert statement["total_units"] == 55
    assert statement["total_reserved"] == 10
    assert statement["total_available"] == 45
    assert statement["distinct_lots"] == 2
    assert statement["earliest_expiry"] == "2026-12-20"
    assert len(statement["lines"]) == 3


def test_customer_statement_all_excludes_closed(conn: sqlite3.Connection) -> None:
    seed(conn)
    result = reports.customer_statement(conn)
    assert [s["customer_code"] for s in result["statements"]] == ["ACME", "BETA"]
    closed = reports.customer_statement(conn, customer_code="GONE")
    assert closed["statements"][0]["total_units"] == 0
    with pytest.raises(NotFoundError):
        reports.customer_statement(conn, customer_code="NOPE")


def test_audit_entries_filters(conn: sqlite3.Connection) -> None:
    seed(conn)
    assert len(reports.audit_entries(conn)) == 2
    assert [e["actor"] for e in reports.audit_entries(conn, entity="chamber")] == ["sam"]
    assert [e["actor"] for e in reports.audit_entries(conn, actor="lee")] == ["lee"]
    since = reports.audit_entries(conn, since="2026-12-26")
    assert [e["actor"] for e in since] == ["lee"]
    until = reports.audit_entries(conn, until="2026-12-25")
    assert [e["actor"] for e in until] == ["sam"]
    with pytest.raises(ValidationError):
        reports.audit_entries(conn, limit=0)
