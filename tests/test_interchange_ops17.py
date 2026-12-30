"""Snapshot v22 completeness: saved views."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer, views
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops17(conn: sqlite3.Connection) -> None:
    views.create_view(
        conn,
        "Expiring soon",
        "lots",
        filter_value={"status": "available", "days": 7},
        owner="sam.reed",
        make_default=True,
        actor="ops",
    )
    views.create_view(
        conn,
        "Open claims",
        "claims",
        filter_value={"status": ["open", "review"]},
        owner="sam.reed",
        shared=True,
        actor="ops",
    )
    # The same name over the same entity under another owner is a
    # different view, with its own default.
    views.create_view(
        conn,
        "Expiring soon",
        "lots",
        owner="lee.park",
        make_default=True,
        actor="lee",
    )


def test_snapshot_v22_round_trip_ops17(conn: sqlite3.Connection) -> None:
    seed_ops17(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["saved_views"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["saved_views"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["saved_views"] == snapshot["saved_views"]
        default = views.get_default_view(fresh, "lots", owner="sam.reed")
        assert default is not None
        assert default["name"] == "Expiring soon"
        assert default["filter"] == {"days": 7, "status": "available"}
        assert views.get_view(fresh, "Open claims", "claims", owner="sam.reed")["shared"]

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["saved_views"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["saved_views"]["skipped"] == 3

        # A default arriving over a different stored default
        # clears the stored one, as set_default_view does.
        views.create_view(fresh, "Frozen only", "lots", owner="sam.reed", actor="ops")
        views.set_default_view(fresh, "Frozen only", "lots", owner="sam.reed", actor="ops")
        moved = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert moved["applied"] is True, moved["errors"]
        default = views.get_default_view(fresh, "lots", owner="sam.reed")
        assert default is not None
        assert default["name"] == "Expiring soon"
        assert not views.get_view(fresh, "Frozen only", "lots", owner="sam.reed")["is_default"]
    finally:
        fresh.close()


def test_snapshot_v21_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 21,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["saved_views"]["created"] == 0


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


def test_snapshot_ops17_guards(conn: sqlite3.Connection) -> None:
    seed_ops17(conn)
    snapshot = interchange.export_snapshot(conn)

    def non_canonical_name(document: dict) -> None:
        document["saved_views"][0]["name"] = "Expiring  soon"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_name)

    def non_canonical_owner(document: dict) -> None:
        document["saved_views"][0]["owner"] = "sam.reed "

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_owner)

    def unknown_entity(document: dict) -> None:
        document["saved_views"][0]["entity"] = "spaceships"

    assert "entity" in _rejected_fresh(snapshot, unknown_entity)

    def non_canonical_filter(document: dict) -> None:
        row = next(r for r in document["saved_views"] if r["entity"] == "lots")
        row["filter_json"] = '{"status": "available", "days": 7}'

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_filter)

    def nested_filter(document: dict) -> None:
        document["saved_views"][0]["filter_json"] = '{"status":{"code":"open"}}'

    assert "scalar" in _rejected_fresh(snapshot, nested_filter)

    def bad_flag(document: dict) -> None:
        document["saved_views"][0]["shared"] = 2

    assert "0 or 1" in _rejected_fresh(snapshot, bad_flag)

    def two_defaults(document: dict) -> None:
        document["saved_views"].append(
            {
                **document["saved_views"][0],
                "name": "Second default",
            }
        )
        document["counts"]["saved_views"] += 1

    assert "already has a default" in _rejected_fresh(snapshot, two_defaults)

    def updated_before_created(document: dict) -> None:
        document["saved_views"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops17_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops17(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE saved_views")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["saved_views"] == []
    with pytest.raises(ValidationError, match="saved_views"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="saved_views"):
        transfer.export_csv(conn, "saved_views")


def test_ops17_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops17(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "saved_view_incoherent" not in names
    assert "saved_view_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["saved_views_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "saved_views")
    assert text.splitlines()[0].startswith("name,entity,filter_json,owner")
    assert "Expiring soon" in text
    assert len(text.splitlines()) == 4

    # A view untouched for over a year needs attention.
    conn.execute(
        "UPDATE saved_views SET updated_at = '2025-01-01T00:00:00Z' WHERE name = 'Open claims'"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "saved_view_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["saved_views_alerts"]["status"] == "degraded"
    assert checks["saved_views_alerts"]["stale_saved_views"] == 1

    # Corrupt the data the way hand edits could: a filter that is
    # not a JSON object and an unknown entity.
    conn.executescript(
        """
        UPDATE saved_views SET filter_json = 'not json'
            WHERE name = 'Open claims';
        UPDATE saved_views SET entity = 'spaceships'
            WHERE owner = 'lee.park';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "saved_view_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["saved_views_alerts"]["incoherent_saved_views"] == 2
