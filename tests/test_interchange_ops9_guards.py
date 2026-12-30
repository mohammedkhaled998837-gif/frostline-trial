"""Snapshot v14 ops9 guards, missing tables, doctor/health/CSV.

Split from test_interchange_ops9.py at the guard seam; the seed and
round-trip tests stay there.
"""

from __future__ import annotations

import copy
import sqlite3

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer
from frostline.errors import ValidationError
from test_interchange_ops9 import ENTITIES, NOW, PARENTS, seed_ops9


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops9_permit_guards(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_permit(document: dict) -> None:
        row = next(r for r in document["permits"] if r["number"] == "PTW-2026-0002")
        row["status"] = "active"
        row["closed_at"] = ""
        row["handback_note"] = ""

    assert "closed" in rejected(revive_permit)

    def new_hazard_under_closed(document: dict) -> None:
        document["permit_hazards"].append(
            {
                "permit_number": "PTW-2026-0002",
                "description": "late hazard",
                "risk_level": "low",
                "created_at": "2026-12-26T09:00:00Z",
            }
        )
        document["counts"]["permit_hazards"] += 1

    assert "children cannot be added" in rejected(new_hazard_under_closed)

    def overlapping_permit(document: dict) -> None:
        document["permits"].append(
            {
                "number": "PTW-2026-0006",
                "permit_type": "hot_work",
                "site_code": "NORTH",
                "chamber_code": "FRZ-1",
                "work_description": "second weld",
                "issuer": "lee",
                "acceptor": "pat",
                "status": "issued",
                "valid_from": "2026-12-26T12:00:00Z",
                "valid_until": "2026-12-26T20:00:00Z",
                "issued_at": "2026-12-26T11:00:00Z",
            }
        )
        document["permit_hazards"].append(
            {
                "permit_number": "PTW-2026-0006",
                "description": "sparks",
                "risk_level": "high",
                "created_at": "2026-12-26T10:00:00Z",
            }
        )
        document["permit_controls"].append(
            {
                "permit_number": "PTW-2026-0006",
                "description": "fire watch",
                "confirmed_at": "2026-12-26T10:30:00Z",
                "confirmed_by": "lee",
                "created_at": "2026-12-26T10:05:00Z",
            }
        )
        document["counts"]["permits"] += 1
        document["counts"]["permit_hazards"] += 1
        document["counts"]["permit_controls"] += 1

    assert "overlap" in _rejected_fresh(snapshot, overlapping_permit)

    def missing_controls(document: dict) -> None:
        document["permit_controls"] = [
            r for r in document["permit_controls"] if r["permit_number"] != "PTW-2026-0004"
        ]
        document["counts"]["permit_controls"] -= 1

    assert "issue gate" in _rejected_fresh(snapshot, missing_controls)


def test_snapshot_ops9_document_guards(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_document(document: dict) -> None:
        row = next(r for r in document["documents"] if r["number"] == "DOC-2020-0003")
        row["status"] = "approved"
        row["obsolete_date"] = ""
        row["obsolete_reason"] = ""

    assert "obsolete" in rejected(revive_document)

    def new_version_under_obsolete(document: dict) -> None:
        document["document_versions"].append(
            {
                "document_number": "DOC-2020-0003",
                "version_no": 2,
                "change_summary": "late revision",
                "author": "lee",
                "created_at": "2026-12-26T09:00:00Z",
            }
        )
        document["counts"]["document_versions"] += 1

    assert "children cannot be added" in rejected(new_version_under_obsolete)

    def version_gap(document: dict) -> None:
        row = next(
            r
            for r in document["document_versions"]
            if r["document_number"] == "DOC-2026-0001" and r["version_no"] == 2
        )
        row["version_no"] = 3

    assert "contiguously" in _rejected_fresh(snapshot, version_gap)


def test_snapshot_ops9_risk_guards(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_risk(document: dict) -> None:
        row = next(r for r in document["risks"] if r["number"] == "RSK-2025-0003")
        row["status"] = "monitoring"
        row["closed_at"] = ""
        row["closure_note"] = ""

    assert "closed" in rejected(revive_risk)

    def new_control_under_closed(document: dict) -> None:
        document["risk_controls"].append(
            {
                "risk_number": "RSK-2025-0003",
                "description": "late control",
                "kind": "preventive",
                "effectiveness": "untested",
                "status": "active",
                "created_at": "2026-12-26T09:00:00Z",
                "updated_at": "2026-12-26T09:00:00Z",
            }
        )
        document["counts"]["risk_controls"] += 1

    assert "children cannot be added" in rejected(new_control_under_closed)

    def residual_not_latest(document: dict) -> None:
        row = next(r for r in document["risks"] if r["number"] == "RSK-2026-0001")
        row["residual_likelihood"] = 1
        row["residual_score"] = 5

    assert "latest review" in _rejected_fresh(snapshot, residual_not_latest)


def test_snapshot_ops9_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "permit_events",
        "permit_isolations",
        "permit_controls",
        "permit_hazards",
        "permits",
        "document_acknowledgements",
        "document_versions",
        "documents",
        "document_retention_policies",
        "risk_reviews",
        "risk_actions",
        "risk_controls",
        "risks",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="permits"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="permits"):
        transfer.export_csv(conn, "permits")


def test_ops9_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    for error_check in ("permit_incoherent", "document_incoherent", "risk_incoherent"):
        assert error_check not in names
    for warning_check in (
        "permit_expired_live",
        "permit_expiring",
        "document_review_overdue",
        "document_disposition_due",
        "document_ack_outstanding",
        "risk_review_overdue",
        "risk_action_overdue",
        "risk_extreme",
    ):
        assert warning_check in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["permits_alerts"]["status"] == "degraded"
    assert checks["documents_alerts"]["status"] == "degraded"
    assert checks["risks_alerts"]["status"] == "degraded"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "PTW-2026-0001,hot_work,NORTH,FRZ-1" in transfer.export_csv(conn, "permits")
    assert "DOC-2026-0001,Receiving procedure,PROCEDURE,lee,NORTH" in transfer.export_csv(
        conn, "documents"
    )
    assert "RSK-2026-0001,temperature,treating" in transfer.export_csv(conn, "risks")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE permits SET acceptor = issuer WHERE id = 1;
        UPDATE document_versions SET superseded_at = ''
            WHERE document_id = 1 AND version_no = 1;
        UPDATE risks SET last_reviewed_on = '2026-12-02'
            WHERE id = 1;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "permit_incoherent" in names
    assert "document_incoherent" in names
    assert "risk_incoherent" in names
