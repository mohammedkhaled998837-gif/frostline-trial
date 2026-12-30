"""Snapshot v21 completeness: address book contacts."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import contacts, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ENTITIES = ("contacts", "contact_methods", "contact_tags")


def seed_ops16(conn: sqlite3.Connection) -> None:
    contacts.create_contact(
        conn,
        "Sam Reed",
        "carrier",
        organisation="Reed Haulage",
        emails=["sam@reed.example", "dispatch@reed.example"],
        phones=["+441234567890"],
        tags=["night-shift", "reefer"],
        notes="Ring before the gate closes",
        actor="ops",
    )
    # The same name under another kind is a different contact, and
    # a shared switchboard may sit on both.
    contacts.create_contact(
        conn,
        "Sam Reed",
        "customer",
        organisation="Reed Foods",
        phones=["+441234567890"],
        actor="ops",
    )
    contacts.create_contact(
        conn,
        "Ada Lovelace",
        "supplier",
        emails=["ada@parts.example"],
        tags=["reefer"],
        actor="lee",
    )
    contacts.archive_contact(conn, "Ada Lovelace", "supplier", actor="lee")


def test_snapshot_v21_round_trip_ops16(conn: sqlite3.Connection) -> None:
    seed_ops16(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["contacts"] == 3
    assert snapshot["counts"]["contact_methods"] == 5
    assert snapshot["counts"]["contact_tags"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        for entity, created in (
            ("contacts", 3),
            ("contact_methods", 5),
            ("contact_tags", 3),
        ):
            assert summary["counts"][entity]["created"] == created, entity

        restored = interchange.export_snapshot(fresh)
        for entity in ENTITIES:
            assert restored[entity] == snapshot[entity], entity
        carrier = contacts.get_contact(fresh, "Sam Reed", "carrier")
        assert carrier["primary_email"] == "sam@reed.example"
        assert carrier["emails"] == ["sam@reed.example", "dispatch@reed.example"]
        assert carrier["tags"] == ["night-shift", "reefer"]
        assert contacts.get_contact(fresh, "Ada Lovelace", "supplier")["status"] == "archived"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["contacts"]["updated"] == 3
        assert converged["counts"]["contact_methods"]["updated"] == 5
        assert converged["counts"]["contact_tags"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["contacts"]["skipped"] == 3
        assert skipped["counts"]["contact_methods"]["skipped"] == 5
        assert skipped["counts"]["contact_tags"]["skipped"] == 3

        # Reordering channels converges slot by slot under update.
        document = copy.deepcopy(snapshot)
        emails = [
            row
            for row in document["contact_methods"]
            if row["contact_kind"] == "carrier" and row["method_type"] == "email"
        ]
        emails[0]["value"], emails[1]["value"] = emails[1]["value"], emails[0]["value"]
        reordered = interchange.import_snapshot(fresh, document, on_conflict="update")
        assert reordered["applied"] is True, reordered["errors"]
        carrier = contacts.get_contact(fresh, "Sam Reed", "carrier")
        assert carrier["primary_email"] == "dispatch@reed.example"
    finally:
        fresh.close()


def test_snapshot_v20_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 20,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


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


def test_snapshot_ops16_guards(conn: sqlite3.Connection) -> None:
    seed_ops16(conn)
    snapshot = interchange.export_snapshot(conn)

    def non_canonical_name(document: dict) -> None:
        document["contacts"][0]["name"] = "Sam  Reed"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_name)

    def non_canonical_email(document: dict) -> None:
        row = next(r for r in document["contact_methods"] if r["method_type"] == "email")
        row["value"] = "Sam@Reed.example"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_email)

    def formatted_phone(document: dict) -> None:
        row = next(r for r in document["contact_methods"] if r["method_type"] == "phone")
        row["value"] = "+44 1234 567890"

    assert "not canonical" in _rejected_fresh(snapshot, formatted_phone)

    def comma_email(document: dict) -> None:
        row = next(r for r in document["contact_methods"] if r["method_type"] == "email")
        row["value"] = "sam,ada@reed.example"

    assert "one address" in _rejected_fresh(snapshot, comma_email)

    def non_canonical_tag(document: dict) -> None:
        document["contact_tags"][0]["tag"] = "Night-Shift"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_tag)

    def missing_contact(document: dict) -> None:
        document["contacts"] = [r for r in document["contacts"] if r["kind"] != "supplier"]
        document["counts"]["contacts"] -= 1

    assert "contact" in _rejected_fresh(snapshot, missing_contact)

    def no_channel(document: dict) -> None:
        document["contact_methods"] = [
            r for r in document["contact_methods"] if r["contact_kind"] != "supplier"
        ]
        document["counts"]["contact_methods"] -= 1

    assert "no email or phone" in _rejected_fresh(snapshot, no_channel)

    def position_gap(document: dict) -> None:
        row = next(
            r
            for r in document["contact_methods"]
            if r["contact_kind"] == "carrier" and r["method_type"] == "email" and r["position"] == 1
        )
        row["position"] = 2

    assert "not contiguous" in _rejected_fresh(snapshot, position_gap)

    def duplicate_value(document: dict) -> None:
        rows = [
            r
            for r in document["contact_methods"]
            if r["contact_kind"] == "carrier" and r["method_type"] == "email"
        ]
        rows[1]["value"] = rows[0]["value"]

    assert "already carries" in _rejected_fresh(snapshot, duplicate_value)

    def updated_before_created(document: dict) -> None:
        document["contacts"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops16_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops16(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in ("contact_tags", "contact_methods", "contacts"):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="contacts"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="contacts"):
        transfer.export_csv(conn, "contacts")


def test_ops16_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops16(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "contact_incoherent" not in names
    assert "contact_archived_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["contacts_alerts"]["status"] == "ok"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "Sam Reed" in transfer.export_csv(conn, "contacts")
    assert "sam@reed.example" in transfer.export_csv(conn, "contact_methods")
    assert "night-shift" in transfer.export_csv(conn, "contact_tags")

    # A contact archived for over a year needs attention.
    conn.execute(
        "UPDATE contacts SET updated_at = '2025-01-01T00:00:00Z' WHERE name = 'Ada Lovelace'"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "contact_archived_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["contacts_alerts"]["status"] == "degraded"
    assert checks["contacts_alerts"]["archived_stale_contacts"] == 1

    # Corrupt the data the way hand edits could: a channel-less
    # contact and a position gap.
    conn.executescript(
        """
        DELETE FROM contact_methods
            WHERE contact_id = (SELECT id FROM contacts WHERE kind = 'supplier');
        UPDATE contact_methods SET position = 5
            WHERE method_type = 'email' AND position = 1;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "contact_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["contacts_alerts"]["status"] == "degraded"
    assert checks["contacts_alerts"]["incoherent_contacts"] >= 1
