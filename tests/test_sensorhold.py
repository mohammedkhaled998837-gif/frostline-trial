"""Service tests for the sensor hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from chambers_helpers import make_chamber, make_sensor
from frostline import chambers, sensorhold
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.sensorhold_schema import apply_sensorhold_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sensorhold_schema(conn)
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    make_sensor(conn, "FZ-01-S2")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    sensor: str = "FZ-01-S1",
    reason: str = "Drifting  2 degrees high",
    **kwargs: object,
) -> dict:
    return sensorhold.place_hold(
        conn,
        sensor,
        reason,
        actor="quality",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS sensor_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="sensor hold table is missing"):
        sensorhold.place_hold(conn, "FZ-01-S1", "Drifting 2 degrees high")
    # The reading-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    sensorhold.refuse_if_sensor_held(conn, "FZ-01-S1")
    with pytest.raises(ValidationError, match="sensor code"):
        sensorhold.refuse_if_sensor_held(conn, "FZ-01-S\u212a1")
    apply_sensorhold_schema(conn)
    apply_sensorhold_schema(conn)  # second apply is a no-op
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    created = sensorhold.place_hold(conn, "fz-01-s1", "Drifting 2 degrees high")
    assert created["sensor_code"] == "FZ-01-S1"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="drift",
        severity="critical",
        note="Against  pair sensor",
        review_by="2027-01-15",
    )
    assert created["sensor_code"] == "FZ-01-S1"
    assert created["category"] == "drift"
    assert created["severity"] == "critical"
    assert created["reason"] == "Drifting 2 degrees high"
    assert created["note"] == "Against pair sensor"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'sensor_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("sensor_hold.placed", f"FZ-01-S1/{created['id']}")
    ]


def test_one_active_hold_per_sensor(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active hold"):
        _hold(hconn, reason="Probe cable frayed")
    other = _hold(hconn, sensor="FZ-01-S2")
    assert other["sensor_code"] == "FZ-01-S2"
    sensorhold.release_hold(hconn, first["id"], actor="quality")
    replacement = _hold(hconn, reason="Probe cable frayed")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in sensorhold.list_holds(hconn, sensor_code="fz-01-s1")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1") == {
        "sensor_code": "FZ-01-S1",
        "on_hold": False,
        "hold": None,
    }
    sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
    created = _hold(hconn, category="communication", severity="critical")
    checked = sensorhold.check_sensor_hold(hconn, "fz-01-s1")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical communication hold"):
        sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
    sensorhold.release_hold(hconn, created["id"])
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1")["on_hold"] is False
    sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.check_sensor_hold(hconn, "FZ-01-S99")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Pair check", review_by="2027-01-15")
    unchanged = sensorhold.update_hold(hconn, created["id"], reason="Drifting 2 degrees high")
    assert unchanged["changed"] == []
    moved = sensorhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="drift",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = sensorhold.release_hold(
        hconn, created["id"], note="Recalibrated  against reference", actor="quality"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Recalibrated against reference"
    assert released["released_by"] == "quality"
    again = sensorhold.release_hold(hconn, created["id"], actor="quality")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        sensorhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'sensor_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "sensor_hold.placed",
        "sensor_hold.updated",
        "sensor_hold.released",
    ]


def test_validation_and_sensor_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="sensor hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="sensor hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="sensor hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="sensor hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="sensor"):
        _hold(hconn, sensor="FZ-01-S99")
    # A sensor already faulty may still be fenced off.
    chambers.set_sensor_status(hconn, "FZ-01-S2", status="faulty")
    assert _hold(hconn, sensor="FZ-01-S2")["status"] == "active"
    chambers.set_sensor_status(hconn, "FZ-01-S1", status="retired")
    with pytest.raises(StateError, match="retired"):
        _hold(hconn)
    with pytest.raises(ValidationError, match="sensor hold id"):
        sensorhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="sensor hold"):
        sensorhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="communication", severity="critical")
    _hold(hconn, sensor="FZ-01-S2", category="damage", severity="minor")
    sensorhold.release_hold(hconn, first["id"])
    assert [hold["sensor_code"] for hold in sensorhold.list_holds(hconn)] == [
        "FZ-01-S2",
        "FZ-01-S1",
    ]
    assert [hold["sensor_code"] for hold in sensorhold.list_holds(hconn, status="active")] == [
        "FZ-01-S2"
    ]
    assert [
        hold["sensor_code"] for hold in sensorhold.list_holds(hconn, category="communication")
    ] == ["FZ-01-S1"]
    assert [hold["sensor_code"] for hold in sensorhold.list_holds(hconn, severity="minor")] == [
        "FZ-01-S2"
    ]
    assert [
        hold["sensor_code"] for hold in sensorhold.list_holds(hconn, sensor_code="fz-01-s1")
    ] == ["FZ-01-S1"]
    with pytest.raises(ValidationError, match="sensor hold status"):
        sensorhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE sensor_holds SET reason = 'Drifting  2 degrees high' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sensorhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        sensorhold.check_sensor_hold(hconn, "FZ-01-S1")
    with pytest.raises(DatabaseError, match="incoherent"):
        sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE sensor_holds SET reason = 'Drifting 2 degrees high', "
        "sensor_code = 'FZ-01-S99' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.get_hold(hconn, created["id"])
    released = sensorhold.release_hold(hconn, created["id"], actor="quality")
    assert released["status"] == "released"
