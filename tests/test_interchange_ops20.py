"""Snapshot v25 completeness: site time zones and opening hours."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, sitehours, sites, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops20(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Africa/Cairo")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Europe/Berlin")
    sitehours.set_timezone(conn, "NORTH", note="Gate hours", actor="ops")
    for day in ("monday", "tuesday", "wednesday", "thursday"):
        sitehours.set_day(conn, "NORTH", day, "08:00", "17:00", actor="ops")
    # Friday night shift runs overnight into Saturday.
    sitehours.set_day(conn, "NORTH", "friday", "22:00", "06:00", actor="ops")
    sitehours.set_timezone(conn, "SOUTH", actor="ops")
    sitehours.set_day(conn, "SOUTH", "saturday", "00:00", "24:00", actor="ops")


def test_snapshot_v25_round_trip_ops20(conn: sqlite3.Connection) -> None:
    seed_ops20(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["site_hours_profiles"] == 2
    assert snapshot["counts"]["site_opening_hours"] == 6
    assert snapshot["site_hours_profiles"][0]["timezone"] == "Africa/Cairo"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_hours_profiles"]["created"] == 2
        assert summary["counts"]["site_opening_hours"]["created"] == 6

        restored = interchange.export_snapshot(fresh)
        assert restored["site_hours_profiles"] == snapshot["site_hours_profiles"]
        assert restored["site_opening_hours"] == snapshot["site_opening_hours"]
        # The restored pattern answers in each site's own zone:
        # Friday 23:00 and Saturday 05:00 Cairo time are inside the
        # overnight window, Saturday 07:00 is after it closes.
        assert sitehours.check_open(fresh, "NORTH", "2026-12-25T21:00:00Z")["open"] is True
        assert sitehours.check_open(fresh, "NORTH", "2026-12-26T03:00:00Z")["open"] is True
        assert sitehours.check_open(fresh, "NORTH", "2026-12-26T05:00:00Z")["open"] is False
        assert sitehours.check_open(fresh, "SOUTH", "2026-12-26T12:00:00Z")["open"] is True

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["site_hours_profiles"]["updated"] == 2
        assert converged["counts"]["site_opening_hours"]["updated"] == 6

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["site_opening_hours"]["skipped"] == 6

        # Republished hours in the document overwrite under update.
        republished = copy.deepcopy(snapshot)
        monday = next(
            row
            for row in republished["site_opening_hours"]
            if row["site_code"] == "NORTH" and row["weekday"] == 0
        )
        monday["opens_at"] = "07:30"
        summary = interchange.import_snapshot(fresh, republished, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        days = sitehours.get_hours(fresh, "NORTH")["days"]
        assert days[0]["opens_at"] == "07:30"
    finally:
        fresh.close()


def test_snapshot_v24_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 24,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["site_hours_profiles"]["created"] == 0
    assert summary["counts"]["site_opening_hours"]["created"] == 0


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


def test_snapshot_ops20_guards(conn: sqlite3.Connection) -> None:
    seed_ops20(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_site(document: dict) -> None:
        document["site_hours_profiles"][0]["site_code"] = "north"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_site)

    def unknown_timezone(document: dict) -> None:
        document["site_hours_profiles"][0]["timezone"] = "Cairo"

    assert "IANA" in _rejected_fresh(snapshot, unknown_timezone)

    def padded_timezone(document: dict) -> None:
        document["site_hours_profiles"][0]["timezone"] = " Africa/Cairo"

    assert _rejected_fresh(snapshot, padded_timezone)

    def unknown_site(document: dict) -> None:
        document["site_hours_profiles"][0]["site_code"] = "GHOST"

    assert "does not exist" in _rejected_fresh(snapshot, unknown_site)

    def weekday_out_of_range(document: dict) -> None:
        document["site_opening_hours"][0]["weekday"] = 7

    assert "between 0 and 6" in _rejected_fresh(snapshot, weekday_out_of_range)

    def weekday_named(document: dict) -> None:
        document["site_opening_hours"][0]["weekday"] = "monday"

    assert "whole number" in _rejected_fresh(snapshot, weekday_named)

    def unpadded_open(document: dict) -> None:
        document["site_opening_hours"][0]["opens_at"] = "8:00"

    assert "not canonical" in _rejected_fresh(snapshot, unpadded_open)

    def midnight_open(document: dict) -> None:
        document["site_opening_hours"][0]["opens_at"] = "24:00"

    assert "opens at" in _rejected_fresh(snapshot, midnight_open)

    def past_midnight_close(document: dict) -> None:
        document["site_opening_hours"][0]["closes_at"] = "24:01"

    assert "closes at" in _rejected_fresh(snapshot, past_midnight_close)

    def empty_window(document: dict) -> None:
        document["site_opening_hours"][0]["closes_at"] = "08:00"

    assert "empty" in _rejected_fresh(snapshot, empty_window)

    def window_without_profile(document: dict) -> None:
        document["site_hours_profiles"] = [
            row for row in document["site_hours_profiles"] if row["site_code"] != "SOUTH"
        ]
        document["counts"]["site_hours_profiles"] = 1

    assert "no profile" in _rejected_fresh(snapshot, window_without_profile)

    def updated_before_created(document: dict) -> None:
        document["site_opening_hours"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops20_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops20(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE site_opening_hours")
    conn.execute("DROP TABLE site_hours_profiles")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["site_hours_profiles"] == []
    assert exported["site_opening_hours"] == []
    with pytest.raises(ValidationError, match="site_hours_profiles"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="site_hours_profiles"):
        transfer.export_csv(conn, "site_hours_profiles")
    with pytest.raises(ValidationError, match="site_opening_hours"):
        transfer.export_csv(conn, "site_opening_hours")
    # Doctor and health skip the absent tables instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hours_profile_incoherent" not in names
    assert "site_opening_hours_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "site_hours_alerts" not in checks


def test_ops20_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops20(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hours_profile_incoherent" not in names
    assert "site_opening_hours_incoherent" not in names
    assert "site_hours_profile_empty" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["site_hours_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "site_hours_profiles")
    assert text.splitlines()[0].startswith("site_code,timezone,note")
    assert "NORTH,Africa/Cairo,Gate hours" in text
    assert len(text.splitlines()) == 3
    text = transfer.export_csv(conn, "site_opening_hours")
    assert text.splitlines()[0].startswith("site_code,weekday,opens_at,closes_at")
    assert "NORTH,4,22:00,06:00" in text
    assert len(text.splitlines()) == 7

    # A profile with no open day reads closed all week.
    sites.create_site(conn, code="EAST", name="East cold store", timezone="UTC")
    sitehours.set_timezone(conn, "EAST", actor="ops")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hours_profile_empty" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["site_hours_alerts"]["status"] == "degraded"
    assert checks["site_hours_alerts"]["empty_profiles"] == 1

    # Corrupt the data the way hand edits could: a zone that is not
    # an IANA name, an unpadded open, a close past midnight, and a
    # window whose profile does not exist.
    conn.executescript(
        """
        UPDATE site_hours_profiles SET timezone = 'Not A Zone'
        WHERE site_code = 'NORTH';
        UPDATE site_opening_hours SET opens_at = '8:00'
        WHERE site_code = 'NORTH' AND weekday = 0;
        UPDATE site_opening_hours SET closes_at = '25:00'
        WHERE site_code = 'NORTH' AND weekday = 1;
        INSERT INTO site_opening_hours (site_code, weekday, opens_at,
            closes_at, created_at, created_by, updated_at, updated_by)
        VALUES ('GHOST', 2, '08:00', '17:00', '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hours_profile_incoherent" in names
    assert "site_opening_hours_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["site_hours_alerts"]["incoherent_profiles"] == 1
    assert checks["site_hours_alerts"]["incoherent_windows"] == 3
