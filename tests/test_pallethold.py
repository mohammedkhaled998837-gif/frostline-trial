"""Service tests for the pallet hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import pallethold, pallets
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.pallethold_schema import apply_pallethold_schema
from frostline.pallets_schema import apply_pallets_schema


def _pallet_type(conn: sqlite3.Connection, code: str = "EUR-1") -> None:
    pallets.create_pallet_type(
        conn,
        code=code,
        name="EUR exchange pallet",
        deposit_cents=1250,
    )


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_pallets_schema(conn)
    apply_pallethold_schema(conn)
    _pallet_type(conn)
    _pallet_type(conn, "PLASTIC-1")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    pallet: str = "EUR-1",
    reason: str = "Deck  boards cracked",
    **kwargs: object,
) -> dict:
    return pallethold.place_hold(
        conn,
        pallet,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    apply_pallets_schema(conn)
    conn.execute("DROP TABLE IF EXISTS pallet_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="pallet hold table is missing"):
        pallethold.place_hold(conn, "EUR-1", "Deck boards cracked")
    # The issue-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    pallethold.refuse_if_pallet_held(conn, "EUR-1")
    with pytest.raises(ValidationError, match="pallet code"):
        pallethold.refuse_if_pallet_held(conn, "EUR-\u212a")
    apply_pallethold_schema(conn)
    apply_pallethold_schema(conn)  # second apply is a no-op
    _pallet_type(conn)
    created = pallethold.place_hold(conn, "eur-1", "Deck boards cracked")
    assert created["pallet_code"] == "EUR-1"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="damage",
        severity="critical",
        note="Pool  roped off",
        review_by="2027-01-15",
    )
    assert created["pallet_code"] == "EUR-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["reason"] == "Deck boards cracked"
    assert created["note"] == "Pool roped off"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'pallet_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("pallet_hold.placed", f"EUR-1/{created['id']}")
    ]


def test_one_active_hold_per_pallet_type(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active pool hold"):
        _hold(hconn, reason="Nails proud of deck")
    other = _hold(hconn, pallet="PLASTIC-1")
    assert other["pallet_code"] == "PLASTIC-1"
    pallethold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Nails proud of deck")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in pallethold.list_holds(hconn, pallet_code="eur-1")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert pallethold.check_pallet_hold(hconn, "EUR-1") == {
        "pallet_code": "EUR-1",
        "on_hold": False,
        "hold": None,
    }
    pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    created = _hold(hconn, category="damage", severity="critical")
    checked = pallethold.check_pallet_hold(hconn, "eur-1")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical damage pool hold"):
        pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    pallethold.release_hold(hconn, created["id"])
    assert pallethold.check_pallet_hold(hconn, "EUR-1")["on_hold"] is False
    pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.check_pallet_hold(hconn, "WOOD-9")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Pool roped off", review_by="2027-01-15")
    unchanged = pallethold.update_hold(hconn, created["id"], reason="Deck boards cracked")
    assert unchanged["changed"] == []
    moved = pallethold.update_hold(
        hconn,
        created["id"],
        note="",
        category="inspection",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = pallethold.release_hold(
        hconn, created["id"], note="Pool  inspected and sorted", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Pool inspected and sorted"
    assert released["released_by"] == "ops"
    again = pallethold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        pallethold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'pallet_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "pallet_hold.placed",
        "pallet_hold.updated",
        "pallet_hold.released",
    ]


def test_validation_and_pallet_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="pallet hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="pallet hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="pallet hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="pallet hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="pallet type"):
        _hold(hconn, pallet="WOOD-9")
    # A retired pallet type takes no new hold.
    pallets.retire_pallet_type(hconn, "PLASTIC-1")
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, pallet="PLASTIC-1")
    with pytest.raises(ValidationError, match="pallet hold id"):
        pallethold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="pallet hold"):
        pallethold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="damage", severity="critical")
    _hold(hconn, pallet="PLASTIC-1", category="contamination", severity="minor")
    pallethold.release_hold(hconn, first["id"])
    assert [hold["pallet_code"] for hold in pallethold.list_holds(hconn)] == [
        "PLASTIC-1",
        "EUR-1",
    ]
    assert [hold["pallet_code"] for hold in pallethold.list_holds(hconn, status="active")] == [
        "PLASTIC-1"
    ]
    assert [hold["pallet_code"] for hold in pallethold.list_holds(hconn, category="damage")] == [
        "EUR-1"
    ]
    assert [hold["pallet_code"] for hold in pallethold.list_holds(hconn, severity="minor")] == [
        "PLASTIC-1"
    ]
    assert [hold["pallet_code"] for hold in pallethold.list_holds(hconn, pallet_code="eur-1")] == [
        "EUR-1"
    ]
    with pytest.raises(ValidationError, match="pallet hold status"):
        pallethold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE pallet_holds SET reason = 'Deck  boards cracked' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        pallethold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        pallethold.check_pallet_hold(hconn, "EUR-1")
    with pytest.raises(DatabaseError, match="incoherent"):
        pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE pallet_holds SET reason = 'Deck boards cracked', pallet_code = 'WOOD-9' "
        "WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.get_hold(hconn, created["id"])
    released = pallethold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
