"""Snapshot v7 completeness: contracts, detention, and tax."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

PARENTS = """
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Stores', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO orders (id, customer_id, reference, status,
    requested_ship_at, shipped_at, carrier, tracking, priority, note,
    created_at) VALUES
    (1, 1, 'ORD-1', 'shipped', '', '2026-12-20T00:00:00Z', '', '',
     0, '', '2026-12-19T00:00:00Z');
INSERT INTO invoices (id, customer_id, number, status, period_start,
    period_end, issued_at, due_at, subtotal_cents, tax_cents,
    total_cents, paid_cents, created_at) VALUES
    (1, 1, 'INV-2026-0001', 'issued', '2026-12-01', '2026-12-31',
     '2026-12-21T00:00:00Z', '', 12975, 0, 12975, 0,
     '2026-12-21T00:00:00Z'),
    (2, 1, 'INV-2026-0002', 'void', '2026-12-01', '2026-12-31',
     '2026-12-21T00:00:00Z', '', 500, 50, 550, 0,
     '2026-12-21T00:00:00Z'),
    (3, 1, 'INV-2026-0003', 'issued', '2026-12-01', '2026-12-31',
     '2026-12-22T00:00:00Z', '', 2500, 250, 2750, 0,
     '2026-12-22T00:00:00Z');
INSERT INTO invoice_lines (id, invoice_id, kind, description,
    qty_units, unit_cents, amount_cents) VALUES
    (1, 1, 'storage', 'Storage', 100, 100, 10000),
    (2, 1, 'detention', 'Dock detention APT-2026-0001', 35, 85, 2975),
    (3, 2, 'detention', 'Dock detention APT-2026-0002', 10, 50, 500),
    (4, 3, 'detention', 'Dock detention APT-2026-0002', 10, 50, 500),
    (5, 3, 'shipping', 'Shipping', 1, 2000, 2000);
"""


def seed_commercial(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO customer_contracts (id, number, customer_id,
            status, valid_from, valid_to, committed_units_per_month,
            shortfall_fee_bps, sla_reference, note, renewed_from_id,
            created_by, created_at, updated_at, activated_at,
            terminated_at, termination_reason) VALUES
            (1, 'CTR-2025-0001', 1, 'expired', '2025-01-01',
             '2025-12-31', 100, 500, 'SLA-1', '', NULL, 'sam',
             '2024-12-01T00:00:00Z', '2026-01-02T00:00:00Z',
             '2025-01-01T00:00:00Z', '', ''),
            (2, 'CTR-2026-0001', 1, 'active', '2026-01-01',
             '2026-12-31', 120, 500, 'SLA-1', '', 1, 'sam',
             '2025-12-01T00:00:00Z', '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z', '', ''),
            (3, 'CTR-2027-0001', 1, 'draft', '2027-01-01',
             '2027-12-31', 150, 250, 'SLA-2', 'renewal', 2, 'lee',
             '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z',
             '', '', ''),
            (4, 'CTR-2026-0002', 2, 'cancelled', '2026-01-01',
             '2026-12-31', 0, 0, '', '', NULL, 'lee',
             '2025-12-01T00:00:00Z', '2026-02-01T00:00:00Z', '',
             '2026-02-01T00:00:00Z', 'customer withdrew');
        INSERT INTO contract_tiers (id, contract_id, min_unit_days,
            storage_cents_per_unit_day, receiving_cents_per_unit,
            picking_cents_per_unit, shipping_cents_per_order) VALUES
            (1, 2, 1000, 90, NULL, NULL, NULL),
            (2, 2, 5000, 80, 40, 30, NULL),
            (3, 3, 1000, 85, NULL, NULL, 500);
        INSERT INTO dock_doors (id, code, name, site_id, kind,
            status, note, created_at, retired_at) VALUES
            (1, 'DOOR-1', 'Door 1', NULL, 'both', 'active', '',
             '2026-01-01T00:00:00Z', '');
        INSERT INTO dock_carriers (id, code, name, contact_name,
            contact_email, contact_phone, status, note, created_at,
            closed_at) VALUES
            (1, 'FAST', 'Fast Haul', '', '', '', 'active', '',
             '2026-01-01T00:00:00Z', '');
        INSERT INTO dock_appointments (id, number, door_id,
            carrier_id, kind, status, window_start, window_end,
            reference_kind, reference_code,
            detention_rate_cents_per_minute, arrived_at,
            loading_started_at, departed_at, closed_at, note,
            created_at) VALUES
            (1, 'APT-2026-0001', 1, 1, 'receive', 'completed',
             '2026-12-20T08:00:00Z', '2026-12-20T10:00:00Z', '', '',
             85, '2026-12-20T08:05:00Z', '2026-12-20T08:10:00Z',
             '2026-12-20T10:35:00Z', '2026-12-20T10:35:00Z', '',
             '2026-12-19T00:00:00Z'),
            (2, 'APT-2026-0002', 1, 1, 'ship', 'completed',
             '2026-12-20T12:00:00Z', '2026-12-20T13:00:00Z',
             'order', 'ORD-1', 50, '2026-12-20T12:00:00Z',
             '2026-12-20T12:05:00Z', '2026-12-20T13:10:00Z',
             '2026-12-20T13:10:00Z', '', '2026-12-19T00:00:00Z'),
            (3, 'APT-2026-0003', 1, 1, 'receive', 'booked',
             '2026-12-28T08:00:00Z', '2026-12-28T10:00:00Z', '', '',
             85, '', '', '', '', '', '2026-12-19T00:00:00Z');
        INSERT INTO dock_detention_assignments (appointment_id,
            customer_id, assigned_at, assigned_by, note) VALUES
            (1, 1, '2026-12-20T11:00:00Z', 'sam', 'agreed payer'),
            (3, 2, '2026-12-19T01:00:00Z', 'lee', '');
        INSERT INTO dock_detention_billing (id, appointment_id,
            invoice_id, detention_minutes, charge_cents, billed_at,
            billed_by, released_at, released_by, release_reason)
            VALUES
            (1, 1, 1, 35, 2975, '2026-12-21T00:00:00Z', 'sam',
             '', '', ''),
            (2, 2, 2, 10, 500, '2026-12-21T00:00:00Z', 'sam',
             '2026-12-22T00:00:00Z', 'sam', 'invoice voided'),
            (3, 2, 3, 10, 500, '2026-12-22T01:00:00Z', 'sam',
             '', '', '');
        INSERT INTO tax_jurisdictions (id, code, name, status, note,
            created_at, retired_at) VALUES
            (1, 'CA-ON', 'Ontario', 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'OLD', 'Old regime', 'retired', '',
             '2025-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO tax_rules (id, jurisdiction_id, charge_kind,
            rate_bps, valid_from, valid_to, status, note,
            created_at, retired_at) VALUES
            (1, 1, 'all', 1000, '2026-01-01', '', 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 1, 'storage', 500, '2026-06-01', '2026-12-31',
             'active', '', '2026-05-01T00:00:00Z', ''),
            (3, 1, 'storage', 400, '2026-01-01', '2026-05-31',
             'retired', '', '2026-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z'),
            (4, 2, 'all', 800, '2025-01-01', '2025-12-31',
             'retired', '', '2025-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z');
        INSERT INTO customer_tax_profiles (customer_id,
            jurisdiction_id, exempt, exemption_certificate,
            exemption_expires_on, note, updated_at) VALUES
            (1, 1, 1, 'CERT-9', '2027-12-31', '',
             '2026-01-01T00:00:00Z'),
            (2, 1, 0, '', '', '', '2026-01-01T00:00:00Z');
        INSERT INTO invoice_tax_lines (id, invoice_id,
            jurisdiction_code, charge_kind, taxable_cents, rate_bps,
            tax_cents, source, reason) VALUES
            (1, 1, 'CA-ON', 'storage', 10000, 0, 0, 'exempt',
             'exempt under certificate CERT-9 (expires 2027-12-31)'),
            (2, 3, 'CA-ON', 'detention', 500, 1000, 50, 'all_rule',
             ''),
            (3, 3, 'CA-ON', 'shipping', 2000, 1000, 200, 'all_rule',
             '');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v7_round_trip_commercial(conn: sqlite3.Connection) -> None:
    seed_commercial(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["customer_contracts"] == 4
    assert snapshot["counts"]["contract_tiers"] == 3
    assert snapshot["counts"]["dock_detention_assignments"] == 2
    assert snapshot["counts"]["dock_detention_billing"] == 3
    assert snapshot["counts"]["tax_jurisdictions"] == 2
    assert snapshot["counts"]["tax_rules"] == 4
    assert snapshot["counts"]["customer_tax_profiles"] == 2
    assert snapshot["counts"]["invoice_tax_lines"] == 3
    renewal = next(
        row for row in snapshot["customer_contracts"] if row["number"] == "CTR-2027-0001"
    )
    assert renewal["renewed_from_number"] == "CTR-2026-0001"

    fresh = db_module.connect(":memory:")
    try:
        # Invoices and orders are not snapshot entities; seed them
        # (and the customers they point at) like claim events.
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["customer_contracts"]["created"] == 4
        assert summary["counts"]["dock_detention_billing"]["created"] == 3
        assert summary["counts"]["invoice_tax_lines"]["created"] == 3
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["customer_contracts"]["updated"] == 4
        assert converged["counts"]["tax_rules"]["updated"] == 4
        assert converged["counts"]["customer_tax_profiles"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["contract_tiers"]["skipped"] == 3
        assert skipped["counts"]["dock_detention_assignments"]["skipped"] == 2
    finally:
        fresh.close()


def test_snapshot_v6_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 6,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["customer_contracts"]["created"] == 0
    assert summary["counts"]["tax_rules"]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def test_snapshot_commercial_contract_guards(conn: sqlite3.Connection) -> None:
    seed_commercial(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_contract(document: dict) -> None:
        row = next(r for r in document["customer_contracts"] if r["number"] == "CTR-2025-0001")
        row["status"] = "active"

    assert "expired" in rejected(revive_contract)

    def overlapping_contract(document: dict) -> None:
        row = next(r for r in document["customer_contracts"] if r["number"] == "CTR-2027-0001")
        row["valid_from"] = "2026-06-01"
        row["renewed_from_number"] = ""

    assert "overlaps" in rejected(overlapping_contract)

    def tier_on_active(document: dict) -> None:
        row = next(
            r
            for r in document["contract_tiers"]
            if r["contract_number"] == "CTR-2026-0001" and r["min_unit_days"] == 1000
        )
        row["storage_cents_per_unit_day"] = 1

    assert "active" in rejected(tier_on_active)

    def empty_tier(document: dict) -> None:
        row = next(r for r in document["contract_tiers"] if r["min_unit_days"] == 5000)
        for field in list(row):
            if field.endswith("_per_unit_day") or field.endswith("_per_unit"):
                row[field] = None
            if field.endswith("_per_order"):
                row[field] = None

    assert "overrides no rate" in rejected(empty_tier)


def test_snapshot_commercial_detention_tax_guards(conn: sqlite3.Connection) -> None:
    seed_commercial(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def wrong_charge(document: dict) -> None:
        row = next(
            r
            for r in document["dock_detention_billing"]
            if r["appointment_number"] == "APT-2026-0001"
        )
        row["charge_cents"] = 2976

    assert "exact derived charge" in rejected(wrong_charge)

    def reassign_held(document: dict) -> None:
        row = next(
            r
            for r in document["dock_detention_assignments"]
            if r["appointment_number"] == "APT-2026-0001"
        )
        row["customer_code"] = "BETA"

    assert "already billed" in rejected(reassign_held)

    def overlapping_rule(document: dict) -> None:
        row = copy.deepcopy(
            next(
                r
                for r in document["tax_rules"]
                if r["charge_kind"] == "storage" and r["status"] == "active"
            )
        )
        row["valid_from"] = "2026-07-01"
        document["tax_rules"].append(row)
        document["counts"]["tax_rules"] += 1

    assert "already covers" in rejected(overlapping_rule)

    def exempt_without_certificate(document: dict) -> None:
        row = next(r for r in document["customer_tax_profiles"] if r["customer_code"] == "ACME")
        row["exemption_certificate"] = ""

    assert "exempt" in rejected(exempt_without_certificate)

    def wrong_tax(document: dict) -> None:
        row = next(r for r in document["invoice_tax_lines"] if r["charge_kind"] == "shipping")
        row["tax_cents"] = 201

    assert "half-up" in rejected(wrong_tax)

    def revive_jurisdiction(document: dict) -> None:
        row = next(r for r in document["tax_jurisdictions"] if r["code"] == "OLD")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_jurisdiction)


def test_snapshot_commercial_missing_tables(conn: sqlite3.Connection) -> None:
    seed_commercial(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "invoice_tax_lines",
        "customer_tax_profiles",
        "tax_rules",
        "tax_jurisdictions",
        "dock_detention_billing",
        "dock_detention_assignments",
        "contract_tiers",
        "customer_contracts",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["customer_contracts"] == []
    assert exported["tax_rules"] == []
    with pytest.raises(ValidationError, match="customer_contracts"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="customer_contracts"):
        transfer.export_csv(conn, "customer_contracts")


def test_commercial_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_commercial(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "contract_window_overlap" not in names
    assert "detention_link_mismatch" not in names
    assert "tax_rule_window_overlap" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["contracts_alerts"]["status"] == "degraded"  # ends 2026-12-31
    assert checks["detention_alerts"]["status"] == "ok"
    assert checks["tax_alerts"]["status"] == "ok"

    for entity in (
        "customer_contracts",
        "contract_tiers",
        "dock_detention_assignments",
        "dock_detention_billing",
        "tax_jurisdictions",
        "tax_rules",
        "customer_tax_profiles",
        "invoice_tax_lines",
    ):
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "CTR-2026-0001,ACME,active" in transfer.export_csv(conn, "customer_contracts")

    # Corrupt the commercial data the way hand edits could.
    conn.executescript(
        """
        UPDATE customer_contracts SET valid_from = '2026-06-01'
            WHERE number = 'CTR-2027-0001';
        UPDATE customer_contracts SET status = 'draft'
            WHERE number = 'CTR-2027-0001';
        UPDATE dock_detention_billing SET charge_cents = 1
            WHERE appointment_id = 1;
        UPDATE tax_rules SET status = 'active', retired_at = '',
            valid_to = '2026-12-31' WHERE id = 3;
        UPDATE customer_tax_profiles
            SET exemption_expires_on = '2026-01-01'
            WHERE customer_id = 1;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "contract_window_overlap" in names
    assert "detention_link_mismatch" in names
    assert "tax_rule_window_overlap" in names
    assert "tax_exemption_expired" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["tax_alerts"]["status"] == "degraded"
