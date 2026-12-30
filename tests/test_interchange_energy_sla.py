"""Snapshot v3 completeness: energy and customer service levels."""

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


def seed_energy_sla(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO sites (id, code, name, timezone, city, country, status,
            created_at) VALUES
            (1, 'EAST', 'East depot', 'UTC', '', '', 'active',
             '2026-01-01T00:00:00Z'),
            (2, 'WEST', 'West depot', 'UTC', '', '', 'closed',
             '2026-01-01T00:00:00Z');
        INSERT INTO chambers (id, code, name, kind, temp_min_milli,
            temp_max_milli, target_milli, status, created_at, site_id) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000,
             'active', '2026-01-01T00:00:00Z', 1),
            (2, 'FZ2', 'Freezer 2', 'freezer', -25000, -18000, -21000,
             'decommissioned', '2026-01-01T00:00:00Z', 1);
        INSERT INTO customers (id, code, name, email, phone,
            billing_terms_days, credit_limit_cents, status, created_at) VALUES
            (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
             '2026-01-01T00:00:00Z'),
            (2, 'OLDCO', 'Old Co', '', '', 30, 0, 'closed',
             '2026-01-01T00:00:00Z');
        INSERT INTO energy_meters (id, code, name, chamber_id, site_id,
            status, serial_number, installed_on, retired_on, note,
            created_at) VALUES
            (1, 'M-FZ1', 'Freezer meter', 1, NULL, 'active', 'SN-1',
             '2026-01-01', '', '', '2026-01-01T00:00:00Z'),
            (2, 'M-EAST', 'Site meter', NULL, 1, 'active', 'SN-2',
             '2026-01-01', '', '', '2026-01-01T00:00:00Z'),
            (3, 'M-OLD', 'Retired meter', 1, NULL, 'retired', 'SN-3',
             '2025-01-01', '2026-06-01', '', '2025-01-01T00:00:00Z'),
            (4, 'M-DEAD', 'Dead scope meter', 2, NULL, 'active', 'SN-4',
             '2026-01-01', '', '', '2026-01-01T00:00:00Z');
        INSERT INTO energy_meter_readings (id, meter_id, read_at,
            cumulative_milli_kwh, reading_kind, note, actor, created_at)
            VALUES
            (1, 1, '2026-12-01T00:00:00Z', 100000, 'normal', '', 'sam',
             '2026-12-01T01:00:00Z'),
            (2, 1, '2026-12-20T00:00:00Z', 125500, 'normal', '', 'sam',
             '2026-12-20T01:00:00Z'),
            (3, 3, '2026-05-01T00:00:00Z', 900000, 'normal', '', 'lee',
             '2026-05-01T01:00:00Z'),
            (4, 3, '2026-06-02T00:00:00Z', 1000, 'reset', 'dial reset',
             'lee', '2026-06-02T01:00:00Z');
        INSERT INTO energy_tariffs (id, code, name, cents_per_kwh,
            effective_from, effective_to, note, created_at) VALUES
            (1, 'T-2026H1', 'First half', 18, '2026-01-01', '2026-05-31',
             '', '2026-01-01T00:00:00Z'),
            (2, 'T-2026H2', 'Second half', 21, '2026-06-01', '', '',
             '2026-05-15T00:00:00Z');
        INSERT INTO customer_service_levels (id, customer_id,
            dispatch_lead_hours, otif_target_bp,
            excursion_tolerance_minutes, effective_from, note,
            created_at, updated_at) VALUES
            (1, 1, 12, 9750, 90, '2026-02-01', 'key account',
             '2026-01-15T00:00:00Z', '2026-02-01T00:00:00Z'),
            (2, 2, 24, 9500, 120, '', '',
             '2026-01-15T00:00:00Z', '2026-01-15T00:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v3_round_trip_energy_and_sla(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["energy_meters"] == 4
    assert snapshot["counts"]["energy_meter_readings"] == 4
    assert snapshot["counts"]["energy_tariffs"] == 2
    assert snapshot["counts"]["customer_service_levels"] == 2
    meter = next(row for row in snapshot["energy_meters"] if row["code"] == "M-EAST")
    assert meter["site_code"] == "EAST"
    assert meter["chamber_code"] == ""

    fresh = db_module.connect(":memory:")
    try:
        # Restoring finished history works: the retired meter, the
        # meter on the decommissioned chamber, and the closed
        # customer's service level all arrive with their parents.
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["energy_meter_readings"]["created"] == 4
        assert summary["counts"]["customer_service_levels"]["created"] == 2
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["energy_meters"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["counts"]["energy_tariffs"]["skipped"] == 2
    finally:
        fresh.close()


def test_snapshot_v2_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 2,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["energy_meters"]["created"] == 0
    assert summary["counts"]["customer_service_levels"]["created"] == 0


def test_snapshot_energy_terminal_and_child_guards(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    snapshot = interchange.export_snapshot(conn)

    revived = copy.deepcopy(snapshot)
    old = next(row for row in revived["energy_meters"] if row["code"] == "M-OLD")
    old["status"] = "active"
    old["retired_on"] = ""
    summary = interchange.import_snapshot(conn, revived, on_conflict="update")
    assert summary["applied"] is False
    assert any("retired" in error["error"] for error in summary["errors"])

    extra = copy.deepcopy(snapshot)
    extra["energy_meter_readings"].append(
        {
            "meter_code": "M-OLD",
            "read_at": "2026-12-21T00:00:00Z",
            "cumulative_milli_kwh": 2000,
            "reading_kind": "normal",
            "note": "",
            "actor": "sam",
            "created_at": "2026-12-21T01:00:00Z",
        }
    )
    extra["counts"]["energy_meter_readings"] += 1
    summary = interchange.import_snapshot(conn, extra, on_conflict="update")
    assert summary["applied"] is False
    assert any("retired" in error["error"] for error in summary["errors"])

    moved = copy.deepcopy(snapshot)
    moved["energy_meters"].append(
        {
            "code": "M-NEW",
            "name": "New meter",
            "chamber_code": "FZ2",
            "site_code": "",
            "status": "active",
            "serial_number": "",
            "installed_on": "",
            "retired_on": "",
            "note": "",
            "created_at": "2026-12-01T00:00:00Z",
        }
    )
    moved["counts"]["energy_meters"] += 1
    summary = interchange.import_snapshot(conn, moved, on_conflict="update")
    assert summary["applied"] is False
    assert any("decommissioned" in error["error"] for error in summary["errors"])


def test_snapshot_energy_and_sla_validation(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    base = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(base)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def both_scopes(document: dict) -> None:
        row = document["energy_meters"][0]
        row["site_code"] = "EAST"

    assert "exactly one" in rejected(both_scopes)

    def backwards(document: dict) -> None:
        document["energy_meter_readings"].append(
            {
                "meter_code": "M-FZ1",
                "read_at": "2026-12-25T00:00:00Z",
                "cumulative_milli_kwh": 1000,
                "reading_kind": "normal",
                "note": "",
                "actor": "sam",
                "created_at": "2026-12-25T01:00:00Z",
            }
        )
        document["counts"]["energy_meter_readings"] += 1

    assert "backwards" in rejected(backwards)

    def tariff_window(document: dict) -> None:
        document["energy_tariffs"][0]["effective_to"] = "2025-12-31"

    assert "effective_to" in rejected(tariff_window)

    def sla_range(document: dict) -> None:
        document["customer_service_levels"][0]["otif_target_bp"] = 10001

    assert "otif_target_bp" in rejected(sla_range)

    def closed_customer(document: dict) -> None:
        row = next(r for r in document["customer_service_levels"] if r["customer_code"] == "OLDCO")
        row["dispatch_lead_hours"] = 6

    assert "closed" in rejected(closed_customer)


def test_snapshot_sla_missing_target_fields(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    base = interchange.export_snapshot(conn)

    # A row creating a new service level must state every target;
    # there is no default to fill the gap with.
    fresh_document = copy.deepcopy(base)
    acme = next(
        r for r in fresh_document["customer_service_levels"] if r["customer_code"] == "ACME"
    )
    del acme["otif_target_bp"]
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, fresh_document)
        assert summary["applied"] is False
        assert any("otif_target_bp is required" in e["error"] for e in summary["errors"])
    finally:
        fresh.close()

    # A row updating a stored level may omit a target and keeps the
    # stored value for it.
    update_document = copy.deepcopy(base)
    acme = next(
        r for r in update_document["customer_service_levels"] if r["customer_code"] == "ACME"
    )
    del acme["otif_target_bp"]
    acme["dispatch_lead_hours"] = 10
    summary = interchange.import_snapshot(conn, update_document, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    stored = conn.execute(
        "SELECT dispatch_lead_hours, otif_target_bp FROM customer_service_levels "
        "WHERE customer_id = 1"
    ).fetchone()
    assert (stored[0], stored[1]) == (10, 9750)


def test_snapshot_missing_energy_tables_typed_error(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.executescript(
        "DROP TABLE customer_service_levels;"
        "DROP TABLE energy_meter_readings;"
        "DROP TABLE energy_meters;"
        "DROP TABLE energy_tariffs;"
    )
    exported = interchange.export_snapshot(conn)
    assert exported["energy_meters"] == []
    assert exported["customer_service_levels"] == []
    with pytest.raises(ValidationError, match="no energy_meters table"):
        interchange.import_snapshot(conn, snapshot)


def test_doctor_and_health_energy_sla_findings(conn: sqlite3.Connection) -> None:
    seed_energy_sla(conn)
    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "active_meter_in_dead_scope" in checks
    assert "energy_meter_reading_stale" in checks
    assert "reading_after_meter_retired" in checks
    assert "service_level_for_closed_customer" in checks
    assert "no_energy_tariff_in_effect" not in checks
    assert "energy_reading_not_monotonic" not in checks

    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["energy_alerts"]["status"] == "degraded"
    assert by_name["sla_alerts"]["status"] == "degraded"

    conn.execute(
        "INSERT INTO energy_meter_readings (meter_id, read_at, "
        "cumulative_milli_kwh, reading_kind, note, actor, created_at) "
        "VALUES (1, '2026-12-25T00:00:00Z', 10, 'normal', '', 'sam', "
        "'2026-12-25T01:00:00Z')"
    )
    conn.execute("DELETE FROM energy_tariffs")
    conn.commit()
    checks = {f["check"] for f in backup_module.doctor(conn, now=NOW)["findings"]}
    assert "energy_reading_not_monotonic" in checks
    assert "no_energy_tariff_in_effect" in checks


def test_csv_export_energy_meters_and_service_levels(
    conn: sqlite3.Connection,
) -> None:
    seed_energy_sla(conn)
    meters = transfer.export_csv(conn, "energy_meters").splitlines()
    assert meters[0].startswith("code,name,chamber_code,site_code")
    assert any(line.startswith("M-EAST,Site meter,,EAST,active") for line in meters)
    levels = transfer.export_csv(conn, "service_levels").splitlines()
    assert levels[0].startswith("customer_code,dispatch_lead_hours")
    assert any(line.startswith("ACME,12,9750,90") for line in levels)


def test_csv_export_missing_domain_tables_typed_error(
    conn: sqlite3.Connection,
) -> None:
    conn.executescript(
        "DROP TABLE customer_service_levels;"
        "DROP TABLE energy_meter_readings;"
        "DROP TABLE energy_meters;"
        "DROP TABLE energy_tariffs;"
        "DROP TABLE maintenance_downtime;"
        "DROP TABLE maintenance_calibrations;"
        "DROP TABLE maintenance_work_orders;"
        "DROP TABLE maintenance_plans;"
        "DROP TABLE maintenance_equipment;"
    )
    with pytest.raises(ValidationError, match="no customer_service_levels table"):
        transfer.export_csv(conn, "service_levels")
    with pytest.raises(ValidationError, match="no energy_meters table"):
        transfer.export_csv(conn, "energy_meters")
    with pytest.raises(ValidationError, match="no maintenance_equipment table"):
        transfer.export_csv(conn, "equipment")


def test_csv_export_chambers_pre_site_database() -> None:
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row
    bare.executescript(
        "CREATE TABLE chambers (code TEXT, name TEXT, kind TEXT, "
        "temp_min_milli INTEGER, temp_max_milli INTEGER, "
        "target_milli INTEGER, status TEXT, created_at TEXT);"
        "INSERT INTO chambers VALUES ('FZ1', 'Freezer', 'freezer', "
        "-25000, -18000, -21000, 'active', '2026-01-01T00:00:00Z');"
    )
    try:
        lines = transfer.export_csv(bare, "chambers").splitlines()
        assert lines[1].startswith("FZ1,Freezer,freezer")
        assert ",,2026-01-01" in lines[1]
    finally:
        bare.close()
