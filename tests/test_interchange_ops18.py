"""Snapshot v23 completeness: units of measure and holidays."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import holidays, interchange, observability, sites, transfer, units
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops18(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="NORTH", name="North cold store")
    units.seed_standard_units(conn, actor="ops")
    units.create_unit(
        conn,
        "case24",
        "case of 24",
        "count",
        factor_num=24,
        description="supplier case",
        actor="ops",
    )
    units.retire_unit(conn, "gross", reason="not used", actor="ops")
    holidays.create_holiday(conn, "2026-12-25", "Christmas Day", recurring=True, actor="ops")
    holidays.create_holiday(
        conn, "2027-01-01", "New Year stocktake", site_code="NORTH", actor="ops"
    )
    # The same name and date at another scope is a different holiday.
    holidays.create_holiday(conn, "2027-01-01", "New Year stocktake", actor="ops")


def test_snapshot_v23_round_trip_ops18(conn: sqlite3.Connection) -> None:
    seed_ops18(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["units_of_measure"] == 16
    assert snapshot["counts"]["holidays"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["units_of_measure"]["created"] == 16
        assert summary["counts"]["holidays"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["units_of_measure"] == snapshot["units_of_measure"]
        assert restored["holidays"] == snapshot["holidays"]
        assert units.convert(fresh, "1", "lb", "kg")["result_exact"] == "45359237/100000000"
        assert units.get_unit(fresh, "gross")["status"] == "retired"
        assert holidays.get_holiday(fresh, "2027-01-01", "New Year stocktake", site_code="NORTH")
        assert holidays.is_business_day(fresh, "2027-12-25")["is_holiday"]

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["units_of_measure"]["updated"] == 16
        assert converged["counts"]["holidays"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["units_of_measure"]["skipped"] == 16
        assert skipped["counts"]["holidays"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v22_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 22,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["units_of_measure"]["created"] == 0
    assert summary["counts"]["holidays"]["created"] == 0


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


def test_snapshot_ops18_guards(conn: sqlite3.Connection) -> None:
    seed_ops18(conn)
    snapshot = interchange.export_snapshot(conn)

    def unreduced_factor(document: dict) -> None:
        row = next(r for r in document["units_of_measure"] if r["code"] == "dz")
        row["factor_num"], row["factor_den"] = 24, 2

    assert "not reduced" in _rejected_fresh(snapshot, unreduced_factor)

    def redefined_base(document: dict) -> None:
        row = next(r for r in document["units_of_measure"] if r["code"] == "kg")
        row["factor_num"] = 2

    assert "base" in _rejected_fresh(snapshot, redefined_base)

    def retired_base(document: dict) -> None:
        row = next(r for r in document["units_of_measure"] if r["code"] == "ea")
        row["status"] = "retired"
        row["retired_at"] = row["updated_at"]

    assert "cannot be retired" in _rejected_fresh(snapshot, retired_base)

    def status_stamp_disagree(document: dict) -> None:
        row = next(r for r in document["units_of_measure"] if r["code"] == "gross")
        row["retired_at"] = ""

    assert "disagree" in _rejected_fresh(snapshot, status_stamp_disagree)

    def non_canonical_name(document: dict) -> None:
        document["holidays"][0]["name"] = "Christmas  Day"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_name)

    def unknown_site(document: dict) -> None:
        row = next(r for r in document["holidays"] if r["site_code"])
        row["site_code"] = "SOUTH"

    assert "SOUTH" in _rejected_fresh(snapshot, unknown_site)

    def bad_flag(document: dict) -> None:
        document["holidays"][0]["recurring"] = 2

    assert "0 or 1" in _rejected_fresh(snapshot, bad_flag)

    def updated_before_created(document: dict) -> None:
        document["holidays"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops18_immutable_unit_definition(conn: sqlite3.Connection) -> None:
    seed_ops18(conn)
    snapshot = interchange.export_snapshot(conn)
    # A code already registered with another definition is refused
    # under every policy; the stored meaning never rewrites.
    fresh = db_module.connect(":memory:")
    try:
        units.create_unit(fresh, "dz", "dozen-ish", "count", factor_num=10)
        for policy in ("skip", "update", "fail"):
            summary = interchange.import_snapshot(fresh, snapshot, on_conflict=policy)
            assert summary["applied"] is False
            assert any("immutable" in error["error"] for error in summary["errors"])
        assert units.get_unit(fresh, "dz")["factor_num"] == 10
    finally:
        fresh.close()


def test_snapshot_ops18_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops18(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE units_of_measure")
    conn.execute("DROP TABLE holidays")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["units_of_measure"] == []
    assert exported["holidays"] == []
    with pytest.raises(ValidationError, match="units_of_measure"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="units_of_measure"):
        transfer.export_csv(conn, "units_of_measure")
    with pytest.raises(ValidationError, match="holidays"):
        transfer.export_csv(conn, "holidays")


def test_ops18_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops18(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "unit_incoherent" not in names
    assert "holiday_incoherent" not in names
    assert "unit_retired_stale" not in names
    assert "holiday_past" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["units_alerts"]["status"] == "ok"
    assert checks["holidays_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "units_of_measure")
    assert text.splitlines()[0].startswith("code,name,dimension,factor_num")
    assert "lb,pound,mass,45359237,100000000" in text
    assert len(text.splitlines()) == 17
    text = transfer.export_csv(conn, "holidays")
    assert text.splitlines()[0].startswith("holiday_date,name,site_code")
    assert "2026-12-25,Christmas Day,,1" in text
    assert len(text.splitlines()) == 4

    # Long-retired units and long-past one-off holidays need attention.
    conn.execute(
        "UPDATE units_of_measure SET created_at = '2024-01-01T00:00:00Z', "
        "retired_at = '2025-01-01T00:00:00Z', "
        "updated_at = '2025-01-01T00:00:00Z' WHERE code = 'gross'"
    )
    conn.execute(
        "UPDATE holidays SET holiday_date = '2024-06-01' WHERE name = 'New Year stocktake' "
        "AND site_code = ''"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "unit_retired_stale" in names
    assert "holiday_past" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["units_alerts"]["status"] == "degraded"
    assert checks["units_alerts"]["stale_retired_units"] == 1
    assert checks["holidays_alerts"]["past_holidays"] == 1

    # Corrupt the data the way hand edits could: a redefined base
    # unit and a holiday pinned to a site that does not exist.
    conn.executescript(
        """
        UPDATE units_of_measure SET factor_num = 2 WHERE code = 'kg';
        UPDATE holidays SET site_code = 'GHOST' WHERE site_code = 'NORTH';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "unit_incoherent" in names
    assert "holiday_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["units_alerts"]["incoherent_units"] == 1
    assert checks["holidays_alerts"]["incoherent_holidays"] == 1
