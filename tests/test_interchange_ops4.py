"""Snapshot v9 completeness: yard, currency, shortfall billing."""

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

# Rate cards and invoices are not snapshot entities, so a restore
# seeds them (and their customers) before importing, the same way
# claim damage events and satisfying counts are seeded.
PARENTS = """
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Stores', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO rate_cards (id, customer_id, name,
    storage_cents_per_unit_day, effective_from, effective_to,
    active, created_at) VALUES
    (1, 1, 'Acme 2026', 40, '2026-01-01', '', 1,
     '2026-01-01T00:00:00Z'),
    (2, NULL, 'Default 2026', 50, '2026-01-01', '', 1,
     '2026-01-01T00:00:00Z');
INSERT INTO invoices (id, customer_id, number, status,
    period_start, period_end, issued_at, subtotal_cents,
    tax_cents, total_cents, created_at) VALUES
    (1, 1, 'INV-2026-0001', 'issued', '2026-01-01', '2026-01-31',
     '2026-02-05T00:00:00Z', 10000, 1000, 11000,
     '2026-02-05T00:00:00Z'),
    (2, 1, 'INV-2026-0002', 'draft', '', '', '', 5000, 500, 5500,
     '2026-12-20T00:00:00Z'),
    (3, 1, 'INV-2026-0003', 'void', '2026-02-01', '2026-02-28',
     '2026-03-05T00:00:00Z', 8000, 800, 8800,
     '2026-03-05T00:00:00Z');
INSERT INTO invoice_lines (id, invoice_id, kind, description,
    qty_units, unit_cents, amount_cents) VALUES
    (1, 1, 'shortfall', 'January shortfall', 168, 20, 3360),
    (2, 3, 'shortfall', 'February shortfall', 100, 20, 2000);
"""


def seed_ops4(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO sites (id, code, name, status, created_at) VALUES
            (1, 'MAIN', 'Main depot', 'active', '2026-01-01T00:00:00Z');
        INSERT INTO dock_doors (id, code, name, kind, status,
            created_at) VALUES
            (1, 'DOOR-1', 'Door 1', 'inbound', 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO dock_carriers (id, code, name, status,
            created_at) VALUES
            (1, 'ACME-CARRIER', 'Acme Haulage', 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO dock_appointments (id, number, door_id,
            carrier_id, kind, status, window_start, window_end,
            arrived_at, created_at) VALUES
            (1, 'APT-2026-0001', 1, 1, 'receive', 'checked_in',
             '2026-12-26T08:00:00Z', '2026-12-26T12:00:00Z',
             '2026-12-26T08:00:00Z', '2026-12-20T00:00:00Z');
        INSERT INTO yard_spots (id, code, name, site_id, kind,
            status, note, created_at, retired_at) VALUES
            (1, 'PLUG-1', 'Plug row 1', 1, 'reefer_plug', 'active',
             '', '2026-01-01T00:00:00Z', ''),
            (2, 'TRL-1', 'Trailer row 1', 1, 'trailer', 'active',
             '', '2026-01-01T00:00:00Z', ''),
            (3, 'TRL-2', 'Trailer row 2', NULL, 'trailer', 'active',
             '', '2026-01-01T00:00:00Z', ''),
            (4, 'OLD-1', 'Old row', 1, 'trailer', 'retired',
             'condemned', '2025-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z'),
            (5, 'CNT-1', 'Container row', 1, 'container', 'active',
             '', '2026-01-01T00:00:00Z', '');
        INSERT INTO yard_vehicles (id, plate, kind, carrier_id,
            reefer_setpoint_milli, tolerance_milli, status, note,
            created_at, retired_at) VALUES
            (1, 'ABC-123', 'reefer_trailer', 1, -20000, 2000,
             'active', '', '2026-01-01T00:00:00Z', ''),
            (2, 'XYZ-9', 'trailer', NULL, NULL, 2000,
             'active', '', '2026-01-01T00:00:00Z', ''),
            (3, 'OLD-7', 'trailer', NULL, NULL, 2000,
             'retired', 'scrapped', '2025-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z');
        INSERT INTO yard_stays (id, vehicle_id, spot_id,
            appointment_id, status, checked_in_at, checked_out_at,
            note, created_at) VALUES
            (1, 1, 1, 1, 'parked', '2026-12-26T08:00:00Z', '',
             '', '2026-12-26T08:00:00Z'),
            (2, 2, 3, NULL, 'departed', '2026-12-20T09:00:00Z',
             '2026-12-21T10:00:00Z', 'overnight',
             '2026-12-20T09:00:00Z');
        INSERT INTO yard_moves (id, stay_id, vehicle_id,
            from_spot_id, to_spot_id, kind, moved_at, actor, note)
            VALUES
            (1, 1, 1, NULL, 1, 'check_in', '2026-12-26T08:00:00Z',
             'sam', ''),
            (2, 2, 2, NULL, 2, 'check_in', '2026-12-20T09:00:00Z',
             'sam', ''),
            (3, 2, 2, 2, 3, 'move', '2026-12-20T15:00:00Z',
             'lee', 'shunted'),
            (4, 2, 2, 3, NULL, 'check_out', '2026-12-21T10:00:00Z',
             'sam', '');
        INSERT INTO yard_temp_checks (id, vehicle_id, stay_id,
            spot_id, checked_at, temp_milli, setpoint_milli,
            tolerance_milli, deviation_milli, excursion, actor, note)
            VALUES
            (1, 1, 1, 1, '2026-12-26T09:00:00Z', -19500, -20000,
             2000, 500, 0, 'sam', ''),
            (2, 1, 1, 1, '2026-12-26T11:30:00Z', -17000, -20000,
             2000, 3000, 1, 'lee', 'warming');
        INSERT INTO currencies (id, code, name, minor_units,
            is_base, status, note, created_at, retired_at) VALUES
            (1, 'USD', 'US dollar', 2, 1, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'EUR', 'Euro', 2, 0, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (3, 'GBP', 'Pound sterling', 2, 0, 'retired', '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO fx_rates (id, from_currency_id, to_currency_id,
            rate_numerator, rate_denominator, valid_from, valid_to,
            source, status, created_at, retired_at) VALUES
            (1, 2, 1, 105, 100, '2026-01-01', '2026-06-30', 'bank',
             'retired', '2026-01-01T00:00:00Z',
             '2026-07-01T00:00:00Z'),
            (2, 2, 1, 11, 10, '2026-01-01', '', 'bank', 'active',
             '2026-07-01T00:00:00Z', ''),
            (3, 3, 1, 127, 100, '2025-01-01', '2026-05-31', 'bank',
             'retired', '2025-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z');
        INSERT INTO rate_card_currencies (rate_card_id, currency_id,
            assigned_at) VALUES (1, 2, '2026-01-02T00:00:00Z');
        INSERT INTO invoice_currencies (invoice_id, currency_code,
            base_currency_code, fx_rate_numerator,
            fx_rate_denominator, subtotal_base_cents,
            tax_base_cents, total_base_cents, snapshotted_at) VALUES
            (1, 'EUR', 'USD', 11, 10, 11000, 1100, 12100,
             '2026-02-05T00:00:00Z'),
            (2, 'EUR', 'USD', NULL, NULL, NULL, NULL, NULL, '');
        INSERT INTO customer_contracts (id, number, customer_id,
            status, valid_from, valid_to,
            committed_units_per_month, shortfall_fee_bps,
            created_at, updated_at, activated_at) VALUES
            (1, 'CTR-2026-0001', 1, 'active', '2026-01-01',
             '2026-12-31', 1000, 5000, '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO contract_shortfall_billing (id, contract_id,
            month, invoice_id, shortfall_unit_days,
            storage_rate_cents, fee_bps, charge_cents, billed_at,
            billed_by, released_at, released_by, release_reason)
            VALUES
            (1, 1, '2026-01', 1, 168, 40, 5000, 3360,
             '2026-02-05T00:00:00Z', 'sam', '', '', ''),
            (2, 1, '2026-02', 3, 100, 40, 5000, 2000,
             '2026-03-05T00:00:00Z', 'sam',
             '2026-03-10T00:00:00Z', 'lee', 'invoice voided');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v9_round_trip_ops4(conn: sqlite3.Connection) -> None:
    seed_ops4(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["yard_spots"] == 5
    assert snapshot["counts"]["yard_vehicles"] == 3
    assert snapshot["counts"]["yard_stays"] == 2
    assert snapshot["counts"]["yard_moves"] == 4
    assert snapshot["counts"]["yard_temp_checks"] == 2
    assert snapshot["counts"]["currencies"] == 3
    assert snapshot["counts"]["fx_rates"] == 3
    assert snapshot["counts"]["rate_card_currencies"] == 1
    assert snapshot["counts"]["invoice_currencies"] == 2
    assert snapshot["counts"]["contract_shortfall_billing"] == 2
    parked = next(r for r in snapshot["yard_stays"] if r["plate"] == "ABC-123")
    assert parked["appointment_number"] == "APT-2026-0001"
    assignment = snapshot["rate_card_currencies"][0]
    assert assignment["customer_code"] == "ACME"
    assert assignment["currency_code"] == "EUR"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["yard_spots"]["created"] == 5
        assert summary["counts"]["yard_stays"]["created"] == 2
        assert summary["counts"]["currencies"]["created"] == 3
        assert summary["counts"]["fx_rates"]["created"] == 3
        assert summary["counts"]["contract_shortfall_billing"]["created"] == 2
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["yard_moves"]["updated"] == 4
        assert converged["counts"]["fx_rates"]["updated"] == 3
        assert converged["counts"]["invoice_currencies"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["yard_vehicles"]["skipped"] == 3
        assert skipped["counts"]["currencies"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v8_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 8,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["yard_spots"]["created"] == 0
    assert summary["counts"]["currencies"]["created"] == 0
    assert summary["counts"]["contract_shortfall_billing"]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def test_snapshot_ops4_yard_guards(conn: sqlite3.Connection) -> None:
    seed_ops4(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_spot(document: dict) -> None:
        row = next(r for r in document["yard_spots"] if r["code"] == "OLD-1")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_spot)

    def wrong_spot_kind(document: dict) -> None:
        row = next(r for r in document["yard_stays"] if r["plate"] == "ABC-123")
        row["spot_code"] = "CNT-1"
        for move in document["yard_moves"]:
            if move["plate"] == "ABC-123":
                move["stay_spot_code"] = "CNT-1"
                move["to_spot_code"] = "CNT-1"

    assert "does not belong" in rejected(wrong_spot_kind)

    def broken_chain(document: dict) -> None:
        row = next(
            r for r in document["yard_moves"] if r["plate"] == "XYZ-9" and r["kind"] == "move"
        )
        row["to_spot_code"] = "TRL-1"

    assert "stays on spot" in rejected(broken_chain)

    def wrong_deviation(document: dict) -> None:
        document["yard_temp_checks"][0]["deviation_milli"] = 900

    assert "deviation" in rejected(wrong_deviation)

    def rewrite_departed(document: dict) -> None:
        row = next(r for r in document["yard_stays"] if r["plate"] == "XYZ-9")
        row["note"] = "rewritten"

    assert "departed" in rejected(rewrite_departed)


def test_snapshot_ops4_currency_shortfall_guards(conn: sqlite3.Connection) -> None:
    seed_ops4(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def second_base(document: dict) -> None:
        row = next(r for r in document["currencies"] if r["code"] == "EUR")
        row["is_base"] = 1

    assert "base" in rejected(second_base)

    def revive_rate(document: dict) -> None:
        row = next(
            r
            for r in document["fx_rates"]
            if r["from_currency_code"] == "EUR" and r["status"] == "retired"
        )
        row["status"] = "active"
        row["retired_at"] = ""

    assert "already covers" in rejected(revive_rate)

    def assign_retired(document: dict) -> None:
        document["rate_card_currencies"][0]["currency_code"] = "GBP"

    assert "retired" in rejected(assign_retired)

    def wrong_total(document: dict) -> None:
        row = next(
            r for r in document["invoice_currencies"] if r["invoice_number"] == "INV-2026-0001"
        )
        row["total_base_cents"] = 99999

    assert "disagrees" in rejected(wrong_total)

    def wrong_charge(document: dict) -> None:
        row = next(r for r in document["contract_shortfall_billing"] if r["month"] == "2026-01")
        row["charge_cents"] = 3000

    assert "exact fee" in rejected(wrong_charge)

    def second_active_link(document: dict) -> None:
        row = next(r for r in document["contract_shortfall_billing"] if r["month"] == "2026-02")
        row["month"] = "2026-01"
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_reason"] = ""

    assert "active" in rejected(second_active_link)


def test_snapshot_ops4_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops4(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "contract_shortfall_billing",
        "invoice_currencies",
        "rate_card_currencies",
        "fx_rates",
        "currencies",
        "yard_temp_checks",
        "yard_moves",
        "yard_stays",
        "yard_vehicles",
        "yard_spots",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["yard_spots"] == []
    assert exported["currencies"] == []
    with pytest.raises(ValidationError, match="yard_spots"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="yard_spots"):
        transfer.export_csv(conn, "yard_spots")


def test_ops4_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops4(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "yard_parked_incoherent" not in names
    assert "yard_stay_ledger_incoherent" not in names
    assert "fx_rate_overlap" not in names
    assert "invoice_currency_incoherent" not in names
    assert "shortfall_link_incoherent" not in names
    assert "yard_excursion_recent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["yard_alerts"]["status"] == "degraded"  # excursion
    assert checks["currency_alerts"]["status"] == "ok"
    assert checks["shortfall_alerts"]["status"] == "ok"

    for entity in (
        "yard_spots",
        "yard_vehicles",
        "yard_stays",
        "yard_moves",
        "yard_temp_checks",
        "currencies",
        "fx_rates",
        "rate_card_currencies",
        "invoice_currencies",
        "contract_shortfall_billing",
    ):
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "PLUG-1,Plug row 1,MAIN,reefer_plug" in transfer.export_csv(conn, "yard_spots")
    assert "EUR,USD,11,10" in transfer.export_csv(conn, "fx_rates")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE yard_spots SET status = 'maintenance'
            WHERE code = 'PLUG-1';
        INSERT INTO fx_rates (from_currency_id, to_currency_id,
            rate_numerator, rate_denominator, valid_from, valid_to,
            source, status, created_at, retired_at) VALUES
            (2, 1, 12, 10, '2026-07-01', '', 'hand', 'active',
             '2026-07-01T00:00:00Z', '');
        UPDATE invoices SET status = 'void'
            WHERE number = 'INV-2026-0001';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "yard_parked_incoherent" in names
    assert "fx_rate_overlap" in names
    assert "shortfall_link_void_invoice" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["shortfall_alerts"]["status"] == "degraded"
