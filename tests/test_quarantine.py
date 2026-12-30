"""Service tests for the location quarantine-zone register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import locations, quarantine
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.quarantine_schema import apply_quarantine_schema
from helpers import seed_chamber


@pytest.fixture()
def qconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_quarantine_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    location: str = "A-01-2",
    reason: str = "Pest  droppings found",
    **kwargs: object,
) -> dict:
    return quarantine.place_hold(
        conn,
        location,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS location_quarantine_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="quarantine hold table is missing"):
        quarantine.place_hold(conn, "A-01-2", "Pest droppings")
    # The movement-side refusal tolerates the missing table.
    quarantine.refuse_if_quarantined(conn, "A-01-2")
    apply_quarantine_schema(conn)
    apply_quarantine_schema(conn)  # second apply is a no-op
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    created = quarantine.place_hold(conn, "a-01-2", "Pest droppings")
    assert created["location_code"] == "A-01-2"


def test_place_canonicalises_and_audits(qconn: sqlite3.Connection) -> None:
    created = _hold(qconn, zone_kind="pest", note="Near  the door", review_by="2027-01-15")
    assert created["location_code"] == "A-01-2"
    assert created["zone_kind"] == "pest"
    assert created["reason"] == "Pest droppings found"
    assert created["note"] == "Near the door"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = qconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'location_quarantine_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("quarantine.placed", f"A-01-2/{created['id']}")
    ]


def test_one_active_hold_per_location(qconn: sqlite3.Connection) -> None:
    first = _hold(qconn)
    with pytest.raises(ConflictError, match="already has active quarantine hold"):
        _hold(qconn, reason="Racking bent")
    other = _hold(qconn, location="A-01-3")
    assert other["location_code"] == "A-01-3"
    quarantine.release_hold(qconn, first["id"], actor="ops")
    replacement = _hold(qconn, reason="Quality investigation")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in quarantine.list_holds(qconn, location_code="a-01-2")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(qconn: sqlite3.Connection) -> None:
    assert quarantine.check_quarantine(qconn, "A-01-2") == {
        "location_code": "A-01-2",
        "quarantined": False,
        "hold": None,
    }
    quarantine.refuse_if_quarantined(qconn, "A-01-2")
    created = _hold(qconn, zone_kind="pest")
    checked = quarantine.check_quarantine(qconn, "a-01-2")
    assert checked["quarantined"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="under pest quarantine"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")
    quarantine.release_hold(qconn, created["id"])
    assert quarantine.check_quarantine(qconn, "A-01-2")["quarantined"] is False
    quarantine.refuse_if_quarantined(qconn, "A-01-2")
    with pytest.raises(NotFoundError, match="location"):
        quarantine.check_quarantine(qconn, "Z-99-9")


def test_update_and_release_lifecycle(qconn: sqlite3.Connection) -> None:
    created = _hold(qconn, zone_kind="pest", note="Near the door", review_by="2027-01-15")
    unchanged = quarantine.update_hold(qconn, created["id"], reason="Pest droppings found")
    assert unchanged["changed"] == []
    moved = quarantine.update_hold(
        qconn, created["id"], note="", zone_kind="quality", review_by="2027-01-20"
    )
    assert moved["changed"] == ["zone_kind", "note", "review_by"]
    assert moved["note"] == ""
    released = quarantine.release_hold(
        qconn, created["id"], note="Deep  cleaned and cleared", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Deep cleaned and cleared"
    assert released["released_by"] == "ops"
    again = quarantine.release_hold(qconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        quarantine.update_hold(qconn, created["id"], reason="Again")
    audit = qconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'location_quarantine_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "quarantine.placed",
        "quarantine.updated",
        "quarantine.released",
    ]


def test_validation_and_location_state(qconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="quarantine reason"):
            _hold(qconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="quarantine note"):
        _hold(qconn, note="x" * 201)
    with pytest.raises(ValidationError, match="zone kind"):
        _hold(qconn, zone_kind="spooky")
    with pytest.raises(ValidationError, match="review by"):
        _hold(qconn, review_by="15/01/2027")
    with pytest.raises(NotFoundError, match="location"):
        _hold(qconn, location="Z-99-9")
    locations.update_location(qconn, "A-01-3", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        _hold(qconn, location="A-01-3")
    with pytest.raises(ValidationError, match="quarantine hold id"):
        quarantine.get_hold(qconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="quarantine hold"):
        quarantine.get_hold(qconn, 999)


def test_list_filters(qconn: sqlite3.Connection) -> None:
    first = _hold(qconn, zone_kind="pest")
    _hold(qconn, location="A-01-3", zone_kind="damage")
    quarantine.release_hold(qconn, first["id"])
    assert [hold["location_code"] for hold in quarantine.list_holds(qconn)] == [
        "A-01-3",
        "A-01-2",
    ]
    assert [hold["location_code"] for hold in quarantine.list_holds(qconn, status="active")] == [
        "A-01-3"
    ]
    assert [hold["location_code"] for hold in quarantine.list_holds(qconn, zone_kind="pest")] == [
        "A-01-2"
    ]
    assert [
        hold["location_code"] for hold in quarantine.list_holds(qconn, location_code="a-01-2")
    ] == ["A-01-2"]
    with pytest.raises(ValidationError, match="quarantine hold status"):
        quarantine.list_holds(qconn, status="pending")


def test_corrupt_rows_fail_closed(qconn: sqlite3.Connection) -> None:
    created = _hold(qconn)
    qconn.execute(
        "UPDATE location_quarantine_holds SET reason = 'Pest  droppings found' WHERE id = ?",
        (created["id"],),
    )
    qconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.get_hold(qconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.check_quarantine(qconn, "A-01-2")
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    qconn.execute(
        "UPDATE location_quarantine_holds SET reason = 'Pest droppings found', "
        "location_code = 'Z-99-9' WHERE id = ?",
        (created["id"],),
    )
    qconn.commit()
    with pytest.raises(NotFoundError, match="location"):
        quarantine.get_hold(qconn, created["id"])
    released = quarantine.release_hold(qconn, created["id"], actor="ops")
    assert released["status"] == "released"
