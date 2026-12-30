"""Service tests for the location hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import locationhold, locations
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.locationhold_schema import apply_locationhold_schema
from helpers import seed_chamber


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_locationhold_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    location: str = "A-01-2",
    reason: str = "Rack  upright bent",
    **kwargs: object,
) -> dict:
    return locationhold.place_hold(
        conn,
        location,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS location_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="location hold table is missing"):
        locationhold.place_hold(conn, "A-01-2", "Rack upright bent")
    # The movement-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    locationhold.refuse_if_location_held(conn, "A-01-2")
    with pytest.raises(ValidationError, match="location code"):
        locationhold.refuse_if_location_held(conn, "A-01-\u212a")
    apply_locationhold_schema(conn)
    apply_locationhold_schema(conn)  # second apply is a no-op
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    created = locationhold.place_hold(conn, "a-01-2", "Rack upright bent")
    assert created["location_code"] == "A-01-2"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="structural",
        severity="critical",
        note="Bay  taped off",
        review_by="2027-01-15",
    )
    assert created["location_code"] == "A-01-2"
    assert created["category"] == "structural"
    assert created["severity"] == "critical"
    assert created["reason"] == "Rack upright bent"
    assert created["note"] == "Bay taped off"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'location_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("location_hold.placed", f"A-01-2/{created['id']}")
    ]


def test_one_active_hold_per_location(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active access hold"):
        _hold(hconn, reason="Sprinkler leaking")
    other = _hold(hconn, location="A-01-3")
    assert other["location_code"] == "A-01-3"
    locationhold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Sprinkler leaking")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in locationhold.list_holds(hconn, location_code="a-01-2")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert locationhold.check_location_hold(hconn, "A-01-2") == {
        "location_code": "A-01-2",
        "on_hold": False,
        "hold": None,
    }
    locationhold.refuse_if_location_held(hconn, "A-01-2")
    created = _hold(hconn, category="structural", severity="critical")
    checked = locationhold.check_location_hold(hconn, "a-01-2")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical structural access hold"):
        locationhold.refuse_if_location_held(hconn, "A-01-2")
    locationhold.release_hold(hconn, created["id"])
    assert locationhold.check_location_hold(hconn, "A-01-2")["on_hold"] is False
    locationhold.refuse_if_location_held(hconn, "A-01-2")
    with pytest.raises(NotFoundError, match="location"):
        locationhold.check_location_hold(hconn, "Z-99-9")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Bay taped off", review_by="2027-01-15")
    unchanged = locationhold.update_hold(hconn, created["id"], reason="Rack upright bent")
    assert unchanged["changed"] == []
    moved = locationhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="maintenance",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = locationhold.release_hold(
        hconn, created["id"], note="Upright  replaced and inspected", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Upright replaced and inspected"
    assert released["released_by"] == "ops"
    again = locationhold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        locationhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'location_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "location_hold.placed",
        "location_hold.updated",
        "location_hold.released",
    ]


def test_validation_and_location_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="location hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="location hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="location hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="location hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="location"):
        _hold(hconn, location="Z-99-9")
    # A location already blocked may still be fenced off.
    locations.update_location(hconn, "A-01-3", status="blocked")
    assert _hold(hconn, location="A-01-3")["status"] == "active"
    locations.update_location(hconn, "A-01-2", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        _hold(hconn)
    with pytest.raises(ValidationError, match="location hold id"):
        locationhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="location hold"):
        locationhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="structural", severity="critical")
    _hold(hconn, location="A-01-3", category="security", severity="minor")
    locationhold.release_hold(hconn, first["id"])
    assert [hold["location_code"] for hold in locationhold.list_holds(hconn)] == [
        "A-01-3",
        "A-01-2",
    ]
    assert [hold["location_code"] for hold in locationhold.list_holds(hconn, status="active")] == [
        "A-01-3"
    ]
    assert [
        hold["location_code"] for hold in locationhold.list_holds(hconn, category="structural")
    ] == ["A-01-2"]
    assert [hold["location_code"] for hold in locationhold.list_holds(hconn, severity="minor")] == [
        "A-01-3"
    ]
    assert [
        hold["location_code"] for hold in locationhold.list_holds(hconn, location_code="a-01-2")
    ] == ["A-01-2"]
    with pytest.raises(ValidationError, match="location hold status"):
        locationhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE location_holds SET reason = 'Rack  upright bent' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        locationhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        locationhold.check_location_hold(hconn, "A-01-2")
    with pytest.raises(DatabaseError, match="incoherent"):
        locationhold.refuse_if_location_held(hconn, "A-01-2")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE location_holds SET reason = 'Rack upright bent', "
        "location_code = 'Z-99-9' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="location"):
        locationhold.get_hold(hconn, created["id"])
    released = locationhold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
