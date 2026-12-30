"""Service tests for the container hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import containerhold, yard
from frostline.containerhold_schema import apply_containerhold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_containerhold_schema(conn)
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    yard.create_vehicle(
        conn,
        plate="RFR-77",
        kind="reefer_container",
        reefer_setpoint_milli=-18000,
    )
    yard.create_vehicle(conn, plate="TRL-204")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    container: str = "MSKU-204",
    reason: str = "Door  seal torn",
    **kwargs: object,
) -> dict:
    return containerhold.place_hold(
        conn,
        container,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS container_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="container hold table is missing"):
        containerhold.place_hold(conn, "MSKU-204", "Door seal torn")
    # The handling-side refusal tolerates the missing table, but
    # still judges the plate it was handed.
    containerhold.refuse_if_container_held(conn, "MSKU-204")
    with pytest.raises(ValidationError, match="container plate"):
        containerhold.refuse_if_container_held(conn, "MSKU-20\u212a")
    apply_containerhold_schema(conn)
    apply_containerhold_schema(conn)  # second apply is a no-op
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    created = containerhold.place_hold(conn, "msku-204", "Door seal torn")
    assert created["container_plate"] == "MSKU-204"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="customs",
        severity="critical",
        note="Box  sealed in yard",
        review_by="2027-01-15",
    )
    assert created["container_plate"] == "MSKU-204"
    assert created["category"] == "customs"
    assert created["severity"] == "critical"
    assert created["reason"] == "Door seal torn"
    assert created["note"] == "Box sealed in yard"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'container_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("container_hold.placed", f"MSKU-204/{created['id']}")
    ]


def test_one_active_hold_per_container(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active cargo hold"):
        _hold(hconn, reason="Floor boards stained")
    other = _hold(hconn, container="RFR-77")
    assert other["container_plate"] == "RFR-77"
    containerhold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Floor boards stained")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in containerhold.list_holds(hconn, container_plate="msku-204")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert containerhold.check_container_hold(hconn, "MSKU-204") == {
        "container_plate": "MSKU-204",
        "on_hold": False,
        "hold": None,
    }
    containerhold.refuse_if_container_held(hconn, "MSKU-204")
    created = _hold(hconn, category="damage", severity="critical")
    checked = containerhold.check_container_hold(hconn, "msku-204")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical damage cargo hold"):
        containerhold.refuse_if_container_held(hconn, "MSKU-204")
    containerhold.release_hold(hconn, created["id"])
    assert containerhold.check_container_hold(hconn, "MSKU-204")["on_hold"] is False
    containerhold.refuse_if_container_held(hconn, "MSKU-204")
    with pytest.raises(NotFoundError, match="container"):
        containerhold.check_container_hold(hconn, "WOOD-9")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Box sealed in yard", review_by="2027-01-15")
    unchanged = containerhold.update_hold(hconn, created["id"], reason="Door seal torn")
    assert unchanged["changed"] == []
    moved = containerhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="inspection",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = containerhold.release_hold(
        hconn, created["id"], note="Customs  cleared the box", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Customs cleared the box"
    assert released["released_by"] == "ops"
    again = containerhold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        containerhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'container_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "container_hold.placed",
        "container_hold.updated",
        "container_hold.released",
    ]


def test_validation_and_container_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="container hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="container hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="container hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="container hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="container"):
        _hold(hconn, container="WOOD-9")
    # A trailer is equipment, but it is not a container to fence.
    with pytest.raises(StateError, match="not a container"):
        _hold(hconn, container="TRL-204")
    # A retired container takes no new hold.
    yard.set_vehicle_status(hconn, "RFR-77", status="retired")
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, container="RFR-77")
    with pytest.raises(ValidationError, match="container hold id"):
        containerhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="container hold"):
        containerhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="damage", severity="critical")
    _hold(hconn, container="RFR-77", category="contamination", severity="minor")
    containerhold.release_hold(hconn, first["id"])
    assert [hold["container_plate"] for hold in containerhold.list_holds(hconn)] == [
        "RFR-77",
        "MSKU-204",
    ]
    assert [
        hold["container_plate"] for hold in containerhold.list_holds(hconn, status="active")
    ] == ["RFR-77"]
    assert [
        hold["container_plate"] for hold in containerhold.list_holds(hconn, category="damage")
    ] == ["MSKU-204"]
    assert [
        hold["container_plate"] for hold in containerhold.list_holds(hconn, severity="minor")
    ] == ["RFR-77"]
    assert [
        hold["container_plate"]
        for hold in containerhold.list_holds(hconn, container_plate="msku-204")
    ] == ["MSKU-204"]
    with pytest.raises(ValidationError, match="container hold status"):
        containerhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE container_holds SET reason = 'Door  seal torn' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        containerhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        containerhold.check_container_hold(hconn, "MSKU-204")
    with pytest.raises(DatabaseError, match="incoherent"):
        containerhold.refuse_if_container_held(hconn, "MSKU-204")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE container_holds SET reason = 'Door seal torn', container_plate = 'WOOD-9' "
        "WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="container"):
        containerhold.get_hold(hconn, created["id"])
    released = containerhold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
