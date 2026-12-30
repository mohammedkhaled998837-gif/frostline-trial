"""Service tests for audit inspection: query, export, summary, retention, integrity."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from frostline import audit, audit_query
from frostline.errors import ConflictError, NotFoundError, ValidationError


def record_at(conn: sqlite3.Connection, ts: str, **kwargs: Any) -> int:
    """Seed one entry through audit.record with a fixed clock."""
    kwargs.setdefault("actor", "ops-alice")
    kwargs.setdefault("action", "order.create")
    kwargs.setdefault("entity", "order")
    kwargs.setdefault("entity_id", "ORD-1")
    with mock.patch("frostline.audit.now_ts", return_value=ts):
        entry_id = audit.record(conn, **kwargs)
    conn.commit()
    return entry_id


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> sqlite3.Connection:
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops-alice", action="order.create")
    record_at(
        conn,
        "2026-12-20T09:00:00Z",
        actor="ops-bob",
        action="order.ship",
        detail={"units": 12, "api_token": "sekrit-value"},
    )
    record_at(
        conn,
        "2026-12-21T10:00:00Z",
        actor="qa-carol",
        action="quality.inspection.complete",
        entity="inspection",
        entity_id="7",
        detail="passed",
    )
    record_at(
        conn,
        "2026-12-26T23:30:00Z",
        actor="ops-alice",
        action="chamber.add",
        entity="chamber",
        entity_id="CH-1",
    )
    return conn


def test_query_filters_and_ordering(seeded: sqlite3.Connection) -> None:
    result = audit_query.query_audit(seeded)
    assert result["total_matching"] == 4
    assert [e["id"] for e in result["entries"]] == [4, 3, 2, 1]

    oldest = audit_query.query_audit(seeded, newest_first=False)
    assert [e["id"] for e in oldest["entries"]] == [1, 2, 3, 4]

    by_actor = audit_query.query_audit(seeded, actor="ops-alice")
    assert by_actor["total_matching"] == 2
    by_prefix = audit_query.query_audit(seeded, actor_prefix="ops-")
    assert by_prefix["total_matching"] == 3
    by_action = audit_query.query_audit(seeded, action_prefix="order.")
    assert by_action["total_matching"] == 2
    by_entity = audit_query.query_audit(seeded, entity="inspection", entity_id="7")
    assert by_entity["total_matching"] == 1
    assert by_entity["entries"][0]["detail"] == "passed"


def test_query_prefix_wildcards_are_literal(seeded: sqlite3.Connection) -> None:
    record_at(seeded, "2026-12-26T23:45:00Z", actor="ops_%", action="order.create")
    result = audit_query.query_audit(seeded, actor_prefix="ops_%")
    assert result["total_matching"] == 1
    assert result["entries"][0]["actor"] == "ops_%"


def test_query_time_window_inclusive(seeded: sqlite3.Connection) -> None:
    window = audit_query.query_audit(
        seeded, since="2026-12-20T09:00:00Z", until="2026-12-21T10:00:00Z"
    )
    assert [e["id"] for e in window["entries"]] == [3, 2]
    # A bare until date covers the whole day, including 23:30.
    whole_day = audit_query.query_audit(seeded, since="2026-12-26", until="2026-12-26")
    assert whole_day["total_matching"] == 1
    with pytest.raises(ValidationError):
        audit_query.query_audit(seeded, since="2026-12-26", until="2026-12-25")
    with pytest.raises(ValidationError):
        audit_query.query_audit(seeded, since="2026-12-26T10:00:00")  # naive


def test_query_pagination_and_validation(seeded: sqlite3.Connection) -> None:
    page = audit_query.query_audit(seeded, limit=2, offset=2)
    assert [e["id"] for e in page["entries"]] == [2, 1]
    assert page["total_matching"] == 4
    with pytest.raises(ValidationError):
        audit_query.query_audit(seeded, limit=0)
    with pytest.raises(ValidationError):
        audit_query.query_audit(seeded, limit=audit_query.MAX_LIMIT + 1)
    with pytest.raises(ValidationError):
        audit_query.query_audit(seeded, actor="ops-alice", actor_prefix="ops-")


def test_detail_decoded_and_redacted(seeded: sqlite3.Connection) -> None:
    entry = audit_query.get_entry(seeded, 2)
    assert entry["detail"] == {"units": 12, "api_token": "***"}
    with pytest.raises(NotFoundError):
        audit_query.get_entry(seeded, 999)


def test_export_csv_formula_safe_and_redacted(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    record_at(
        seeded,
        "2026-12-26T23:50:00Z",
        actor="=cmd|evil",
        action="order.create",
        detail={"note": "=2+2", "password": "hunter2"},
    )
    target = tmp_path / "audit.csv"
    result = audit_query.export_audit(seeded, target)
    assert result["rows"] == 5
    assert result["truncated"] is False
    rows = list(csv.DictReader(io.StringIO(target.read_text(encoding="utf-8"))))
    assert [int(r["id"]) for r in rows] == [1, 2, 3, 4, 5]  # chronological
    assert rows[4]["actor"] == "'=cmd|evil"
    detail = json.loads(rows[4]["detail"].lstrip("'"))
    assert detail == {"note": "=2+2", "password": "***"}
    assert "sekrit-value" not in target.read_text(encoding="utf-8")


def test_export_json_and_overwrite_guard(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "nested" / "audit.json"
    result = audit_query.export_audit(
        seeded, target, export_format="json", action_prefix="order.", limit=1
    )
    assert result["rows"] == 1
    assert result["total_matching"] == 2
    assert result["truncated"] is True
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["entries"][0]["action"] == "order.create"
    with pytest.raises(ConflictError):
        audit_query.export_audit(seeded, target, export_format="json")
    audit_query.export_audit(seeded, target, export_format="json", overwrite=True)
    with pytest.raises(ValidationError):
        audit_query.export_audit(seeded, tmp_path / "x.xml", export_format="xml")


def test_summary_counts_and_taxonomy(seeded: sqlite3.Connection) -> None:
    result = audit_query.summary(seeded, top=2)
    assert result["total_entries"] == 4
    assert result["busiest_actors"][0] == {"actor": "ops-alice", "entries": 2}
    assert len(result["busiest_actors"]) == 2
    assert {row["day"]: row["entries"] for row in result["by_day"]} == {
        "2026-12-20": 2,
        "2026-12-21": 1,
        "2026-12-26": 1,
    }
    taxonomy = {row["action"]: row for row in result["taxonomy"]}
    assert taxonomy["order.create"]["entities"] == ["order"]
    assert taxonomy["chamber.add"]["entries"] == 1
    windowed = audit_query.summary(seeded, since="2026-12-21", until="2026-12-21")
    assert windowed["total_entries"] == 1


def test_retention_report_buckets_and_horizon(seeded: sqlite3.Connection) -> None:
    record_at(seeded, "2024-06-01T00:00:00Z", action="chamber.add", entity="chamber")
    result = audit_query.retention_report(seeded, retention_days=365, now="2026-12-27T00:00:00Z")
    assert result["total_entries"] == 5
    assert result["beyond_horizon"] == 1
    assert result["oldest_beyond_horizon_at"] == "2024-06-01T00:00:00Z"
    assert result["oldest_entry_at"] == "2024-06-01T00:00:00Z"
    assert result["newest_entry_at"] == "2026-12-26T23:30:00Z"
    assert sum(result["age_buckets"].values()) == 5
    assert result["age_buckets"]["days_0_30"] == 4
    assert result["age_buckets"]["days_over_365"] == 1
    assert result["deletion"] == "not_performed"
    # Nothing was deleted by asking.
    assert audit_query.query_audit(seeded)["total_matching"] == 5
    with pytest.raises(ValidationError):
        audit_query.retention_report(seeded, retention_days=0)
    with pytest.raises(ValidationError):
        audit_query.retention_report(seeded, now="2026-12-27T00:00:00")  # naive


def test_retention_empty_trail(conn: sqlite3.Connection) -> None:
    result = audit_query.retention_report(conn, now="2026-12-27T00:00:00Z")
    assert result["total_entries"] == 0
    assert result["oldest_entry_at"] is None
    assert result["beyond_horizon"] == 0


def test_integrity_clean_trail(seeded: sqlite3.Connection) -> None:
    result = audit_query.integrity_check(seeded, now="2026-12-27T00:00:00Z")
    assert result["ok"] is True
    assert result["total_entries"] == 4
    assert result["first_id"] == 1
    assert result["last_id"] == 4


def test_integrity_detects_tampering(seeded: sqlite3.Connection) -> None:
    # Simulate outside-the-application edits on a throwaway database:
    # a deleted row, a blanked actor, a backwards and a future stamp.
    seeded.execute("DELETE FROM audit_log WHERE id = 2")
    seeded.execute("UPDATE audit_log SET actor = '  ' WHERE id = 3")
    seeded.execute("UPDATE audit_log SET created_at = '2026-12-19T00:00:00Z' WHERE id = 4")
    record_at(seeded, "2027-06-01T00:00:00Z", action="order.create")
    seeded.commit()
    result = audit_query.integrity_check(seeded, now="2026-12-27T00:00:00Z")
    assert result["ok"] is False
    assert result["problems"]["missing_ids"] == 1
    assert result["samples"]["missing_id_ranges"] == [{"from_id": 2, "to_id": 2}]
    assert result["problems"]["blank_actor"] == 1
    assert result["problems"]["out_of_order_timestamps"] == 1
    assert result["problems"]["future_timestamps"] == 1


def test_integrity_malformed_timestamp(seeded: sqlite3.Connection) -> None:
    seeded.execute("UPDATE audit_log SET created_at = 'not-a-time' WHERE id = 1")
    seeded.commit()
    result = audit_query.integrity_check(seeded, now="2026-12-27T00:00:00Z")
    assert result["ok"] is False
    assert result["problems"]["malformed_timestamps"] == 1
    assert result["samples"]["malformed_timestamp_ids"] == [1]
