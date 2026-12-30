"""Service tests for chamber defrost schedules."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chambers, defrost
from frostline.defrost_schema import apply_defrost_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

# 2026-12-28 is a Monday.
MONDAY = "2026-12-28"


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_defrost_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    chambers.create_chamber(
        conn,
        code="CH-01",
        name="Chiller one",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5_000,
        target_milli=2_000,
    )
    yield conn


def _schedule(
    conn: sqlite3.Connection,
    *,
    chamber: str = "FZ-01",
    weekday: str | int = "monday",
    starts_at: str = "02:30",
    duration: int = 45,
    **kwargs: object,
) -> dict:
    return defrost.create_schedule(
        conn,
        chamber,
        weekday,
        starts_at,
        duration,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS chamber_defrost_schedules")
    conn.commit()
    with pytest.raises(DatabaseError, match="defrost schedule table is missing"):
        defrost.create_schedule(conn, "FZ-01", "monday", "02:30", 45)
    apply_defrost_schema(conn)
    apply_defrost_schema(conn)  # second apply is a no-op
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    created = defrost.create_schedule(conn, "fz-01", "mon", "2:30", 45)
    assert created["chamber_code"] == "FZ-01"
    assert created["starts_at"] == "02:30"
    assert created["ends_at"] == "03:15"
    assert created["day"] == "monday"


def test_create_canonicalises_and_audits(dconn: sqlite3.Connection) -> None:
    created = _schedule(dconn, note="  Coil A  ")
    assert created["weekday"] == 0
    assert created["note"] == "Coil A"
    assert created["enabled"] is True
    assert created["crosses_midnight"] is False
    audit = dconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'chamber_defrost_schedule'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("defrost.created", f"FZ-01/{created['id']}")
    ]


def test_overlap_identity_and_disabled(dconn: sqlite3.Connection) -> None:
    _schedule(dconn)
    with pytest.raises(ConflictError, match="already has a defrost schedule"):
        _schedule(dconn, duration=30)
    with pytest.raises(ConflictError, match="overlaps schedule"):
        _schedule(dconn, starts_at="03:00", duration=30)
    # Touching runs and another chamber share cleanly.
    touching = _schedule(dconn, starts_at="03:15", duration=30)
    other = _schedule(dconn, chamber="CH-01")
    assert touching["ends_at"] == "03:45"
    assert other["chamber_code"] == "CH-01"
    # A disabled run may sit on top, but enabling it may not.
    parked = _schedule(dconn, starts_at="02:45", duration=30, enabled=False)
    with pytest.raises(ConflictError, match="overlaps schedule"):
        defrost.update_schedule(dconn, parked["id"], enabled=True)


def test_sunday_spill_blocks_monday(dconn: sqlite3.Connection) -> None:
    late = _schedule(dconn, weekday="sunday", starts_at="23:40", duration=45)
    assert late["ends_at"] == "00:25"
    assert late["crosses_midnight"] is True
    with pytest.raises(ConflictError, match="overlaps schedule"):
        _schedule(dconn, weekday="monday", starts_at="00:15", duration=30)
    early = _schedule(dconn, weekday="monday", starts_at="00:25", duration=30)
    assert early["day"] == "monday"


def test_next_run_check_and_upcoming(dconn: sqlite3.Connection) -> None:
    _schedule(dconn)
    _schedule(dconn, weekday="thursday")
    _schedule(dconn, chamber="CH-01", weekday="tuesday", starts_at="01:00", duration=20)
    first = defrost.next_run(dconn, "FZ-01", f"{MONDAY}T00:00:00Z")
    assert first["next_run"]["run_starts_at"] == f"{MONDAY}T02:30:00Z"
    assert first["next_run"]["run_ends_at"] == f"{MONDAY}T03:15:00Z"
    exact = defrost.next_run(dconn, "FZ-01", f"{MONDAY}T02:30:00Z")
    assert exact["next_run"]["run_starts_at"] == f"{MONDAY}T02:30:00Z"
    later = defrost.next_run(dconn, "FZ-01", f"{MONDAY}T02:31:00Z")
    assert later["next_run"]["run_starts_at"] == "2026-12-31T02:30:00Z"
    assert defrost.check_defrost(dconn, "FZ-01", f"{MONDAY}T02:45:00Z")["defrosting"] is True
    assert defrost.check_defrost(dconn, "FZ-01", f"{MONDAY}T03:15:00Z")["defrosting"] is False
    upcoming = defrost.upcoming(dconn, after=f"{MONDAY}T00:00:00Z")
    assert [(run["chamber_code"], run["run_starts_at"]) for run in upcoming] == [
        ("FZ-01", f"{MONDAY}T02:30:00Z"),
        ("CH-01", "2026-12-29T01:00:00Z"),
        ("FZ-01", "2026-12-31T02:30:00Z"),
    ]
    # A chamber with only a parked pattern has no next run.
    _schedule(dconn, chamber="CH-01", weekday="friday", enabled=False)
    for schedule in defrost.list_schedules(dconn, chamber_code="CH-01", enabled=True):
        defrost.update_schedule(dconn, schedule["id"], enabled=False)
    assert defrost.next_run(dconn, "CH-01", f"{MONDAY}T00:00:00Z")["next_run"] is None


def test_check_spillover_from_sunday(dconn: sqlite3.Connection) -> None:
    _schedule(dconn, weekday="sunday", starts_at="23:40", duration=45)
    # Monday 2027-01-04 00:10 is inside the Sunday run's spill.
    result = defrost.check_defrost(dconn, "FZ-01", "2027-01-04T00:10:00Z")
    assert result["defrosting"] is True
    assert result["current"][0]["run_starts_at"] == "2027-01-03T23:40:00Z"
    assert result["current"][0]["run_ends_at"] == "2027-01-04T00:25:00Z"
    assert result["next_run"]["run_starts_at"] == "2027-01-10T23:40:00Z"


def test_update_and_delete_lifecycle(dconn: sqlite3.Connection) -> None:
    created = _schedule(dconn, note="Coil A")
    unchanged = defrost.update_schedule(dconn, created["id"], starts_at="02:30")
    assert unchanged["changed"] == []
    moved = defrost.update_schedule(dconn, created["id"], starts_at="03:00", note="")
    assert moved["changed"] == ["starts_at", "note"]
    assert moved["note"] == ""
    parked = defrost.update_schedule(dconn, created["id"], enabled=False)
    assert parked["enabled"] is False
    assert defrost.next_run(dconn, "FZ-01", f"{MONDAY}T00:00:00Z")["next_run"] is None
    deleted = defrost.delete_schedule(dconn, created["id"], actor="ops")
    assert deleted["deleted"] is True
    with pytest.raises(NotFoundError, match="defrost schedule"):
        defrost.get_schedule(dconn, created["id"])
    audit = dconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'chamber_defrost_schedule' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "defrost.created",
        "defrost.updated",
        "defrost.updated",
        "defrost.deleted",
    ]


def test_validation_and_chamber_state(dconn: sqlite3.Connection) -> None:
    for bad_duration in (0, 721, True, "45"):
        with pytest.raises(ValidationError, match="duration"):
            _schedule(dconn, duration=bad_duration)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="weekday"):
        _schedule(dconn, weekday="funday")
    with pytest.raises(ValidationError, match="defrost start"):
        _schedule(dconn, starts_at="24:00")
    for bad_note in ("Bad\nnote", "x" * 201, "Bad\u202enote"):
        with pytest.raises(ValidationError, match="defrost note"):
            _schedule(dconn, note=bad_note)
    with pytest.raises(ValidationError, match="enabled must be true or false"):
        _schedule(dconn, enabled=1)
    with pytest.raises(NotFoundError, match="chamber"):
        _schedule(dconn, chamber="FZ-99")
    with pytest.raises(ValidationError, match="schedule id"):
        defrost.get_schedule(dconn, True)  # type: ignore[arg-type]
    # Decommissioned: no new or re-enabled runs, but parking,
    # rewording, and deleting the recorded pattern still work.
    existing = _schedule(dconn, chamber="CH-01")
    chambers.update_chamber(dconn, "CH-01", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        _schedule(dconn, chamber="CH-01", weekday="tuesday")
    reworded = defrost.update_schedule(dconn, existing["id"], note="History")
    assert reworded["changed"] == ["note"]
    with pytest.raises(StateError, match="decommissioned"):
        defrost.update_schedule(dconn, existing["id"], starts_at="04:00")
    defrost.update_schedule(dconn, existing["id"], enabled=False)
    with pytest.raises(StateError, match="decommissioned"):
        defrost.update_schedule(dconn, existing["id"], enabled=True)
    assert defrost.delete_schedule(dconn, existing["id"])["deleted"] is True


def test_list_filters(dconn: sqlite3.Connection) -> None:
    _schedule(dconn)
    _schedule(dconn, weekday="thursday", enabled=False)
    _schedule(dconn, chamber="CH-01", weekday="tuesday")
    assert len(defrost.list_schedules(dconn)) == 3
    assert len(defrost.list_schedules(dconn, chamber_code="fz-01")) == 2
    assert len(defrost.list_schedules(dconn, weekday="thu")) == 1
    assert len(defrost.list_schedules(dconn, enabled=False)) == 1
    assert len(defrost.list_schedules(dconn, limit=2, offset=2)) == 1


def test_corrupt_rows_fail_closed(dconn: sqlite3.Connection) -> None:
    created = _schedule(dconn)
    dconn.execute(
        "UPDATE chamber_defrost_schedules SET starts_at = '2:30' WHERE id = ?",
        (created["id"],),
    )
    dconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        defrost.get_schedule(dconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        defrost.check_defrost(dconn, "FZ-01", f"{MONDAY}T02:45:00Z")
    # A hand-restored overlapping enabled run poisons the chamber set.
    dconn.execute(
        "UPDATE chamber_defrost_schedules SET starts_at = '02:30' WHERE id = ?",
        (created["id"],),
    )
    stamp = created["created_at"]
    dconn.execute(
        "INSERT INTO chamber_defrost_schedules (chamber_code, weekday, starts_at, "
        "duration_minutes, note, enabled, created_at, created_by, updated_at, updated_by) "
        "VALUES ('FZ-01', 0, '03:00', 30, '', 1, ?, 'ops', ?, 'ops')",
        (stamp, stamp),
    )
    dconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        defrost.list_schedules(dconn, chamber_code="FZ-01")
