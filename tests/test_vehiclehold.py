"""Service tests for the vehicle hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import vehiclehold, yard
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.vehiclehold_schema import apply_vehiclehold_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_vehiclehold_schema(conn)
    yard.create_vehicle(conn, plate="TRL-204")
    yard.create_vehicle(conn, plate="CNT-77", kind="container")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    vehicle: str = "TRL-204",
    reason: str = "Landing  leg cracked",
    **kwargs: object,
) -> dict:
    return vehiclehold.place_hold(
        conn,
        vehicle,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS vehicle_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="vehicle hold table is missing"):
        vehiclehold.place_hold(conn, "TRL-204", "Landing leg cracked")
    # The dispatch-side refusal tolerates the missing table, but
    # still judges the plate it was handed.
    vehiclehold.refuse_if_vehicle_held(conn, "TRL-204")
    with pytest.raises(ValidationError, match="vehicle plate"):
        vehiclehold.refuse_if_vehicle_held(conn, "TRL-20\u212a")
    apply_vehiclehold_schema(conn)
    apply_vehiclehold_schema(conn)  # second apply is a no-op
    yard.create_vehicle(conn, plate="TRL-204")
    created = vehiclehold.place_hold(conn, "trl-204", "Landing leg cracked")
    assert created["vehicle_plate"] == "TRL-204"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="damage",
        severity="critical",
        note="Keys  locked away",
        review_by="2027-01-15",
    )
    assert created["vehicle_plate"] == "TRL-204"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["reason"] == "Landing leg cracked"
    assert created["note"] == "Keys locked away"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'vehicle_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("vehicle_hold.placed", f"TRL-204/{created['id']}")
    ]


def test_one_active_hold_per_vehicle(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active roadworthiness hold"):
        _hold(hconn, reason="Brake line leaking")
    other = _hold(hconn, vehicle="CNT-77")
    assert other["vehicle_plate"] == "CNT-77"
    vehiclehold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Brake line leaking")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in vehiclehold.list_holds(hconn, vehicle_plate="trl-204")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204") == {
        "vehicle_plate": "TRL-204",
        "on_hold": False,
        "hold": None,
    }
    vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    created = _hold(hconn, category="damage", severity="critical")
    checked = vehiclehold.check_vehicle_hold(hconn, "trl-204")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical damage roadworthiness hold"):
        vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    vehiclehold.release_hold(hconn, created["id"])
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204")["on_hold"] is False
    vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.check_vehicle_hold(hconn, "TRL-999")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Keys locked away", review_by="2027-01-15")
    unchanged = vehiclehold.update_hold(hconn, created["id"], reason="Landing leg cracked")
    assert unchanged["changed"] == []
    moved = vehiclehold.update_hold(
        hconn,
        created["id"],
        note="",
        category="inspection",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = vehiclehold.release_hold(
        hconn, created["id"], note="Leg  replaced and inspected", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Leg replaced and inspected"
    assert released["released_by"] == "ops"
    again = vehiclehold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        vehiclehold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'vehicle_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "vehicle_hold.placed",
        "vehicle_hold.updated",
        "vehicle_hold.released",
    ]


def test_validation_and_vehicle_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="vehicle hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="vehicle hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="vehicle hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="vehicle hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="vehicle"):
        _hold(hconn, vehicle="TRL-999")
    # Caller fields are judged before the register, so a bad
    # reason on an unknown vehicle is a validation error.
    with pytest.raises(ValidationError, match="vehicle hold reason"):
        _hold(hconn, vehicle="TRL-999", reason="")
    # A retired vehicle takes no new hold.
    yard.set_vehicle_status(hconn, "CNT-77", status="retired", actor="ops")
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, vehicle="CNT-77")
    with pytest.raises(ValidationError, match="vehicle hold id"):
        vehiclehold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="vehicle hold"):
        vehiclehold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="damage", severity="critical")
    _hold(hconn, vehicle="CNT-77", category="documentation", severity="minor")
    vehiclehold.release_hold(hconn, first["id"])
    assert [hold["vehicle_plate"] for hold in vehiclehold.list_holds(hconn)] == [
        "CNT-77",
        "TRL-204",
    ]
    assert [hold["vehicle_plate"] for hold in vehiclehold.list_holds(hconn, status="active")] == [
        "CNT-77"
    ]
    assert [hold["vehicle_plate"] for hold in vehiclehold.list_holds(hconn, category="damage")] == [
        "TRL-204"
    ]
    assert [hold["vehicle_plate"] for hold in vehiclehold.list_holds(hconn, severity="minor")] == [
        "CNT-77"
    ]
    assert [
        hold["vehicle_plate"] for hold in vehiclehold.list_holds(hconn, vehicle_plate="trl-204")
    ] == ["TRL-204"]
    with pytest.raises(ValidationError, match="vehicle hold status"):
        vehiclehold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE vehicle_holds SET reason = 'Landing  leg cracked' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        vehiclehold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        vehiclehold.check_vehicle_hold(hconn, "TRL-204")
    with pytest.raises(DatabaseError, match="incoherent"):
        vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    # Releasing judges only the hold itself, so a canonical
    # orphan can still be released as the repair path, while
    # reads and rewording refuse the unknown vehicle.
    hconn.execute(
        "UPDATE vehicle_holds SET reason = 'Landing leg cracked', "
        "vehicle_plate = 'TRL-999' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.get_hold(hconn, created["id"])
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.update_hold(hconn, created["id"], reason="Still cracked")
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.list_holds(hconn)
    released = vehiclehold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
