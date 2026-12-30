"""Deep boundary tests for audit query, retention, and integrity.

These pin literal prefix escaping (backslash and underscore, not just
percent), retention bucket edges at exact day counts, horizon
equality, integrity gap ranges with sample capping, and the
clock-skew boundary for future timestamps.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from frostline import audit, audit_query
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = "2027-01-01T00:00:00Z"
NOW_DT = datetime(2027, 1, 1, tzinfo=UTC)


def record_at(conn: sqlite3.Connection, ts: str, **kwargs: Any) -> int:
    kwargs.setdefault("actor", "ops-alice")
    kwargs.setdefault("action", "order.create")
    kwargs.setdefault("entity", "order")
    kwargs.setdefault("entity_id", "ORD-1")
    with mock.patch("frostline.audit.now_ts", return_value=ts):
        entry_id = audit.record(conn, **kwargs)
    conn.commit()
    return entry_id


def ts_days_before(days: int, *, seconds: int = 0) -> str:
    moment = NOW_DT - timedelta(days=days, seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# -- prefix escaping -------------------------------------------------------------


def test_actor_prefix_backslash_is_literal(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops\\alice")
    record_at(conn, "2026-12-20T09:00:00Z", actor="opsXalice")
    result = audit_query.query_audit(conn, actor_prefix="ops\\")
    assert result["total_matching"] == 1
    assert result["entries"][0]["actor"] == "ops\\alice"


def test_action_prefix_underscore_is_literal(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z", action="order_create")
    record_at(conn, "2026-12-20T09:00:00Z", action="orderXcreate")
    result = audit_query.query_audit(conn, action_prefix="order_")
    assert result["total_matching"] == 1
    assert result["entries"][0]["action"] == "order_create"


def test_prefix_matching_whole_value_and_empty_prefix(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops-alice")
    record_at(conn, "2026-12-20T09:00:00Z", actor="qa-bob")
    assert audit_query.query_audit(conn, actor_prefix="ops-alice")["total_matching"] == 1
    assert audit_query.query_audit(conn, actor_prefix="")["total_matching"] == 2
    assert audit_query.query_audit(conn, actor_prefix="ops-alice-x")["total_matching"] == 0


def test_entity_filter_case_insensitive_entity_id_exact(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z", entity="chamber", entity_id="CH-1")
    assert audit_query.query_audit(conn, entity="CHAMBER")["total_matching"] == 1
    assert audit_query.query_audit(conn, entity_id="ch-1")["total_matching"] == 0
    assert audit_query.query_audit(conn, entity_id="CH-1")["total_matching"] == 1


def test_since_equals_until_instant_inclusive(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z")
    record_at(conn, "2026-12-20T08:00:01Z")
    result = audit_query.query_audit(
        conn, since="2026-12-20T08:00:00Z", until="2026-12-20T08:00:00Z"
    )
    assert [e["id"] for e in result["entries"]] == [1]
    with pytest.raises(ValidationError):
        audit_query.query_audit(conn, since="2026-12-20T08:00:01Z", until="2026-12-20T08:00:00Z")


def test_offset_beyond_total_and_limit_maximum(conn: sqlite3.Connection) -> None:
    for hour in range(3):
        record_at(conn, f"2026-12-20T0{hour}:00:00Z")
    page = audit_query.query_audit(conn, limit=audit_query.MAX_LIMIT, offset=10)
    assert page["entries"] == []
    assert page["returned"] == 0
    assert page["total_matching"] == 3
    last = audit_query.query_audit(conn, limit=1, offset=2, newest_first=False)
    assert [e["id"] for e in last["entries"]] == [3]


def test_nested_detail_secrets_redacted(conn: sqlite3.Connection) -> None:
    entry_id = record_at(
        conn,
        "2026-12-20T08:00:00Z",
        detail={"outer": {"api_key": "sekrit", "units": 3}, "note": "ok"},
    )
    entry = audit_query.get_entry(conn, entry_id)
    assert entry["detail"] == {"outer": {"api_key": "***", "units": 3}, "note": "ok"}


# -- export boundaries ------------------------------------------------------------


def test_export_truncated_boundary(conn: sqlite3.Connection, tmp_path: Path) -> None:
    for hour in range(3):
        record_at(conn, f"2026-12-20T0{hour}:00:00Z")
    exact = audit_query.export_audit(conn, tmp_path / "exact.csv", limit=3)
    assert exact["rows"] == 3
    assert exact["truncated"] is False
    cut = audit_query.export_audit(conn, tmp_path / "cut.csv", limit=2)
    assert cut["rows"] == 2
    assert cut["total_matching"] == 3
    assert cut["truncated"] is True


def test_export_empty_trail_writes_header_only(conn: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "empty.csv"
    result = audit_query.export_audit(conn, target)
    assert result["rows"] == 0
    assert result["truncated"] is False
    assert target.read_text(encoding="utf-8") == ",".join(audit_query.EXPORT_COLUMNS) + "\n"


def test_summary_top_ties_break_alphabetically(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z", actor="zoe")
    record_at(conn, "2026-12-20T09:00:00Z", actor="amy")
    record_at(conn, "2026-12-20T10:00:00Z", actor="zoe")
    record_at(conn, "2026-12-20T11:00:00Z", actor="amy")
    record_at(conn, "2026-12-20T12:00:00Z", actor="max")
    summary = audit_query.summary(conn, top=2)
    assert summary["busiest_actors"] == [
        {"actor": "amy", "entries": 2},
        {"actor": "zoe", "entries": 2},
    ]
    assert summary["total_entries"] == 5


# -- retention boundaries ----------------------------------------------------------


def test_retention_bucket_exact_day_edges(conn: sqlite3.Connection) -> None:
    for days in (0, 30, 31, 90, 91, 180, 181, 365, 366):
        record_at(conn, ts_days_before(days))
    # One future-stamped entry still lands in the youngest bucket.
    record_at(conn, "2027-01-02T00:00:00Z")
    report = audit_query.retention_report(conn, retention_days=365, now=NOW)
    assert report["age_buckets"] == {
        "days_0_30": 3,  # today, exactly 30 days, future
        "days_31_90": 2,  # 31 and exactly 90
        "days_91_180": 2,  # 91 and exactly 180
        "days_181_365": 2,  # 181 and exactly 365
        "days_over_365": 1,  # 366
    }
    assert sum(report["age_buckets"].values()) == report["total_entries"] == 10


def test_retention_horizon_equality_not_beyond(conn: sqlite3.Connection) -> None:
    record_at(conn, ts_days_before(365))  # exactly at the horizon
    record_at(conn, ts_days_before(365, seconds=1))  # one second beyond
    report = audit_query.retention_report(conn, retention_days=365, now=NOW)
    assert report["horizon"] == ts_days_before(365)
    assert report["beyond_horizon"] == 1
    assert report["oldest_beyond_horizon_at"] == ts_days_before(365, seconds=1)
    assert report["deletion"] == "not_performed"


def test_retention_days_bounds(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z")
    assert audit_query.retention_report(conn, retention_days=1, now=NOW)["retention_days"] == 1
    with pytest.raises(ValidationError):
        audit_query.retention_report(conn, retention_days=0, now=NOW)
    with pytest.raises(ValidationError):
        audit_query.retention_report(conn, retention_days=36501, now=NOW)
    with pytest.raises(ValidationError):
        audit_query.retention_report(conn, now=datetime(2027, 1, 1))  # naive


# -- integrity boundaries ------------------------------------------------------------


def seed_entries(conn: sqlite3.Connection, count: int) -> list[int]:
    return [record_at(conn, f"2026-12-20T{hour:02d}:00:00Z") for hour in range(count)]


def test_integrity_multiple_gap_ranges_and_sample_cap(conn: sqlite3.Connection) -> None:
    ids = seed_entries(conn, 10)
    conn.execute("DELETE FROM audit_log WHERE id IN (?, ?, ?, ?)", (ids[1], ids[2], ids[5], ids[8]))
    conn.commit()
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["ok"] is False
    assert result["problems"]["missing_ids"] == 4
    assert result["samples"]["missing_id_ranges"] == [
        {"from_id": ids[1], "to_id": ids[2]},
        {"from_id": ids[5], "to_id": ids[5]},
        {"from_id": ids[8], "to_id": ids[8]},
    ]
    capped = audit_query.integrity_check(conn, now=NOW, sample_limit=1)
    assert capped["problems"]["missing_ids"] == 4  # count stays complete
    assert len(capped["samples"]["missing_id_ranges"]) == 1


def test_integrity_first_id_gap_not_counted(conn: sqlite3.Connection) -> None:
    """A trail starting above id 1 (archived head) is not a gap."""
    ids = seed_entries(conn, 3)
    conn.execute("DELETE FROM audit_log WHERE id = ?", (ids[0],))
    conn.commit()
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["first_id"] == ids[1]
    assert result["problems"]["missing_ids"] == 0
    assert result["ok"] is True


def test_integrity_future_skew_boundary(conn: sqlite3.Connection) -> None:
    record_at(conn, "2027-01-01T00:15:00Z")  # exactly at the 15-minute skew
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["problems"]["future_timestamps"] == 0
    record_at(conn, "2027-01-01T00:15:01Z")  # one second beyond
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["problems"]["future_timestamps"] == 1
    assert result["samples"]["future_timestamp_ids"] == [2]


def test_integrity_equal_timestamps_not_out_of_order(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T08:00:00Z")
    record_at(conn, "2026-12-20T08:00:00Z")
    record_at(conn, "2026-12-20T07:59:59Z")
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["problems"]["out_of_order_timestamps"] == 1
    assert result["samples"]["out_of_order_ids"] == [3]


def test_integrity_malformed_timestamp_does_not_reset_order(
    conn: sqlite3.Connection,
) -> None:
    record_at(conn, "2026-12-20T10:00:00Z")
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('ops', 'order.create', 'order', 'ORD-2', '{}', 'not-a-time')"
    )
    conn.commit()
    record_at(conn, "2026-12-20T09:00:00Z")  # earlier than the pre-malformed latest
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["problems"]["malformed_timestamps"] == 1
    assert result["problems"]["out_of_order_timestamps"] == 1
    assert result["samples"]["out_of_order_ids"] == [3]


def test_integrity_blank_fields_whitespace_counts(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('  ', '', ' ', 'ORD-1', '{}', '2026-12-20T08:00:00Z')"
    )
    conn.commit()
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["problems"]["blank_actor"] == 1
    assert result["problems"]["blank_action"] == 1
    assert result["problems"]["blank_entity"] == 1
    assert result["ok"] is False


def test_integrity_empty_trail(conn: sqlite3.Connection) -> None:
    result = audit_query.integrity_check(conn, now=NOW)
    assert result["ok"] is True
    assert result["total_entries"] == 0
    assert result["first_id"] is None
    assert result["last_id"] is None
