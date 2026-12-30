"""Service tests for the chamber access-hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chamberhold, chambers
from frostline.chamberhold_schema import apply_chamberhold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


def _chamber(conn: sqlite3.Connection, code: str) -> None:
    chambers.create_chamber(
        conn,
        code=code,
        name=f"Chamber {code}",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_chamberhold_schema(conn)
    _chamber(conn, "FZ-01")
    _chamber(conn, "FZ-02")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    chamber: str = "FZ-01",
    reason: str = "Refrigerant  leak at evaporator",
    **kwargs: object,
) -> dict:
    return chamberhold.place_hold(
        conn,
        chamber,
        reason,
        actor="safety",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS chamber_access_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="chamber access hold table is missing"):
        chamberhold.place_hold(conn, "FZ-01", "Refrigerant leak")
    # The movement-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    chamberhold.refuse_if_access_held(conn, "FZ-01")
    with pytest.raises(ValidationError, match="chamber code"):
        chamberhold.refuse_if_access_held(conn, "FZ-\u212a1")
    apply_chamberhold_schema(conn)
    apply_chamberhold_schema(conn)  # second apply is a no-op
    _chamber(conn, "FZ-01")
    created = chamberhold.place_hold(conn, "fz-01", "Refrigerant leak")
    assert created["chamber_code"] == "FZ-01"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="safety",
        severity="critical",
        note="Evaporator  coil B",
        review_by="2027-01-15",
    )
    assert created["chamber_code"] == "FZ-01"
    assert created["category"] == "safety"
    assert created["severity"] == "critical"
    assert created["reason"] == "Refrigerant leak at evaporator"
    assert created["note"] == "Evaporator coil B"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'chamber_access_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("chamber_hold.placed", f"FZ-01/{created['id']}")
    ]


def test_one_active_hold_per_chamber(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active access hold"):
        _hold(hconn, reason="Calibration overdue")
    other = _hold(hconn, chamber="FZ-02")
    assert other["chamber_code"] == "FZ-02"
    chamberhold.release_hold(hconn, first["id"], actor="safety")
    replacement = _hold(hconn, reason="Door seal torn")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in chamberhold.list_holds(hconn, chamber_code="fz-01")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert chamberhold.check_chamber_hold(hconn, "FZ-01") == {
        "chamber_code": "FZ-01",
        "on_hold": False,
        "hold": None,
    }
    chamberhold.refuse_if_access_held(hconn, "FZ-01")
    created = _hold(hconn, category="contamination", severity="critical")
    checked = chamberhold.check_chamber_hold(hconn, "fz-01")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical contamination access hold"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    chamberhold.release_hold(hconn, created["id"])
    assert chamberhold.check_chamber_hold(hconn, "FZ-01")["on_hold"] is False
    chamberhold.refuse_if_access_held(hconn, "FZ-01")
    with pytest.raises(NotFoundError, match="chamber"):
        chamberhold.check_chamber_hold(hconn, "FZ-99")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Coil B", review_by="2027-01-15")
    unchanged = chamberhold.update_hold(
        hconn, created["id"], reason="Refrigerant leak at evaporator"
    )
    assert unchanged["changed"] == []
    moved = chamberhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="maintenance",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = chamberhold.release_hold(
        hconn, created["id"], note="Leak  repaired and chamber aired", actor="safety"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Leak repaired and chamber aired"
    assert released["released_by"] == "safety"
    again = chamberhold.release_hold(hconn, created["id"], actor="safety")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        chamberhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'chamber_access_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "chamber_hold.placed",
        "chamber_hold.updated",
        "chamber_hold.released",
    ]


def test_validation_and_chamber_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="chamber hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="chamber hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="chamber hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="chamber hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="chamber"):
        _hold(hconn, chamber="FZ-99")
    # A chamber already in maintenance may still be fenced off.
    chambers.update_chamber(hconn, "FZ-02", status="maintenance")
    assert _hold(hconn, chamber="FZ-02")["status"] == "active"
    chambers.update_chamber(hconn, "FZ-01", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        _hold(hconn)
    with pytest.raises(ValidationError, match="chamber hold id"):
        chamberhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="chamber access hold"):
        chamberhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="contamination", severity="critical")
    _hold(hconn, chamber="FZ-02", category="calibration", severity="minor")
    chamberhold.release_hold(hconn, first["id"])
    assert [hold["chamber_code"] for hold in chamberhold.list_holds(hconn)] == [
        "FZ-02",
        "FZ-01",
    ]
    assert [hold["chamber_code"] for hold in chamberhold.list_holds(hconn, status="active")] == [
        "FZ-02"
    ]
    assert [
        hold["chamber_code"] for hold in chamberhold.list_holds(hconn, category="contamination")
    ] == ["FZ-01"]
    assert [hold["chamber_code"] for hold in chamberhold.list_holds(hconn, severity="minor")] == [
        "FZ-02"
    ]
    assert [
        hold["chamber_code"] for hold in chamberhold.list_holds(hconn, chamber_code="fz-01")
    ] == ["FZ-01"]
    with pytest.raises(ValidationError, match="chamber hold status"):
        chamberhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE chamber_access_holds SET reason = 'Refrigerant  leak at evaporator' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberhold.check_chamber_hold(hconn, "FZ-01")
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE chamber_access_holds SET reason = 'Refrigerant leak at evaporator', "
        "chamber_code = 'FZ-99' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="chamber"):
        chamberhold.get_hold(hconn, created["id"])
    released = chamberhold.release_hold(hconn, created["id"], actor="safety")
    assert released["status"] == "released"
