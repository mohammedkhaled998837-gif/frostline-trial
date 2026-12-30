"""Snapshot v30 completeness: chamber energy budgets."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import chamberbudget, chambers, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops25(conn: sqlite3.Connection) -> None:
    for code, name in (("FZ-01", "Freezer one"), ("FZ-02", "Freezer two")):
        chambers.create_chamber(
            conn,
            code=code,
            name=name,
            kind="freezer",
            temp_min_milli=-25_000,
            temp_max_milli=-18_000,
            target_milli=-21_000,
        )
    chamberbudget.create_budget(
        conn, "FZ-01", "2026-11", 12_000_000, alert_percent=90, note="Peak season", actor="ops"
    )
    # A parked December ceiling restores parked and stays off variance.
    chamberbudget.create_budget(
        conn, "FZ-01", "2026-12", 10_000_000, alert_percent=85, enabled=False, actor="ops"
    )
    chamberbudget.create_budget(conn, "FZ-02", "2026-11", 8_000_000, actor="ops")


def test_snapshot_v30_round_trip_ops25(conn: sqlite3.Connection) -> None:
    seed_ops25(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["chamber_energy_budgets"] == 3
    assert snapshot["chamber_energy_budgets"][0]["chamber_code"] == "FZ-01"
    assert snapshot["chamber_energy_budgets"][0]["period_month"] == "2026-11"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["chamber_energy_budgets"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["chamber_energy_budgets"] == snapshot["chamber_energy_budgets"]
        assert chamberbudget.get_budget(fresh, "FZ-01", "2026-12")["enabled"] is False
        assert chamberbudget.get_budget(fresh, "FZ-01", "2026-11")["budget_kwh"] == "12000"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["chamber_energy_budgets"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["chamber_energy_budgets"]["skipped"] == 3

        # A reworded, raised ceiling overwrites under update.
        raised = copy.deepcopy(snapshot)
        for row in raised["chamber_energy_budgets"]:
            if row["chamber_code"] == "FZ-01" and row["period_month"] == "2026-11":
                row["note"] = "Peak season, revised"
                row["budget_milli_kwh"] = 13_500_000
        summary = interchange.import_snapshot(fresh, raised, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        budget = chamberbudget.get_budget(fresh, "FZ-01", "2026-11")
        assert budget["note"] == "Peak season, revised"
        assert budget["budget_milli_kwh"] == 13_500_000
    finally:
        fresh.close()


def test_snapshot_v29_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 29,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["chamber_energy_budgets"]["created"] == 0


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops25_guards(conn: sqlite3.Connection) -> None:
    seed_ops25(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_chamber(document: dict) -> None:
        document["chamber_energy_budgets"][0]["chamber_code"] = "fz-01"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_chamber)

    def unknown_chamber(document: dict) -> None:
        document["chamber_energy_budgets"][0]["chamber_code"] = "FZ-99"

    assert "not in the chamber register" in _rejected_fresh(snapshot, unknown_chamber)

    def month_not_real(document: dict) -> None:
        document["chamber_energy_budgets"][0]["period_month"] = "2026-13"

    assert "real month" in _rejected_fresh(snapshot, month_not_real)

    def month_unpadded(document: dict) -> None:
        document["chamber_energy_budgets"][0]["period_month"] = "2026-1"

    assert "YYYY-MM" in _rejected_fresh(snapshot, month_unpadded)

    def budget_zero(document: dict) -> None:
        document["chamber_energy_budgets"][0]["budget_milli_kwh"] = 0

    assert "budget must be" in _rejected_fresh(snapshot, budget_zero)

    def budget_missing(document: dict) -> None:
        del document["chamber_energy_budgets"][0]["budget_milli_kwh"]

    assert "budget_milli_kwh is required" in _rejected_fresh(snapshot, budget_missing)

    def alert_too_large(document: dict) -> None:
        document["chamber_energy_budgets"][0]["alert_percent"] = 201

    assert "alert percent" in _rejected_fresh(snapshot, alert_too_large)

    def alert_missing(document: dict) -> None:
        del document["chamber_energy_budgets"][0]["alert_percent"]

    assert "alert_percent is required" in _rejected_fresh(snapshot, alert_missing)

    def enabled_not_flag(document: dict) -> None:
        document["chamber_energy_budgets"][0]["enabled"] = 2

    assert _rejected_fresh(snapshot, enabled_not_flag)

    def padded_note(document: dict) -> None:
        document["chamber_energy_budgets"][0]["note"] = " Peak season "

    assert "not canonical" in _rejected_fresh(snapshot, padded_note)

    def invisible_note(document: dict) -> None:
        document["chamber_energy_budgets"][0]["note"] = "peak\u200b"

    assert _rejected_fresh(snapshot, invisible_note)

    def lookalike_actor(document: dict) -> None:
        document["chamber_energy_budgets"][0]["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        document["chamber_energy_budgets"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops25_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops25(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE chamber_energy_budgets")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["chamber_energy_budgets"] == []
    with pytest.raises(ValidationError, match="chamber_energy_budgets"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="chamber_energy_budgets"):
        transfer.export_csv(conn, "chamber_energy_budgets")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_energy_budget_incoherent" not in names
    assert "chamber_energy_budget_decommissioned" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "chamber_energy_budgets_alerts" not in checks


def test_ops25_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops25(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_energy_budget_incoherent" not in names
    assert "chamber_energy_budget_decommissioned" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_energy_budgets_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "chamber_energy_budgets")
    assert text.splitlines()[0].startswith("chamber_code,period_month,budget_milli_kwh")
    assert "FZ-01,2026-11,12000000,90" in text
    assert len(text.splitlines()) == 4

    # An enabled budget on a decommissioned chamber needs attention.
    chambers.update_chamber(conn, "FZ-02", status="decommissioned")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_energy_budget_decommissioned" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_energy_budgets_alerts"]["status"] == "degraded"
    assert checks["chamber_energy_budgets_alerts"]["decommissioned_budgets"] == 1

    # Corrupt the data the way hand edits could: a padded note, a
    # case-fold twin budget, and one for a chamber that is gone.
    conn.executescript(
        """
        UPDATE chamber_energy_budgets SET note = ' Peak season '
        WHERE chamber_code = 'FZ-01' AND period_month = '2026-11';
        INSERT INTO chamber_energy_budgets (chamber_code, period_month,
            budget_milli_kwh, alert_percent, note, enabled, created_at,
            created_by, updated_at, updated_by)
        VALUES ('fz-01', '2026-11', 12000000, 90, '', 1,
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops');
        INSERT INTO chamber_energy_budgets (chamber_code, period_month,
            budget_milli_kwh, alert_percent, note, enabled, created_at,
            created_by, updated_at, updated_by)
        VALUES ('FZ-99', '2026-11', 9000000, 90, '', 1,
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_energy_budget_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded note, twin shape plus both twin rows, the twin's
    # unmatched chamber code, and the ghost chamber.
    assert checks["chamber_energy_budgets_alerts"]["incoherent_budgets"] == 6
