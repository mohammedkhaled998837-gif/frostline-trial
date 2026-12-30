"""Service tests for the supplier quality-hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import purchasing, supplierhold
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.supplierhold_schema import apply_supplierhold_schema


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_supplierhold_schema(conn)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    purchasing.create_supplier(conn, code="FILM-CO", name="Film Co")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    supplier: str = "GLOVE-CO",
    reason: str = "Nitrile  gloves split on arrival",
    **kwargs: object,
) -> dict:
    return supplierhold.place_hold(
        conn,
        supplier,
        reason,
        actor="qa",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS supplier_quality_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="supplier quality hold table is missing"):
        supplierhold.place_hold(conn, "GLOVE-CO", "Gloves split")
    # The purchasing-side refusal tolerates the missing table.
    supplierhold.refuse_if_on_quality_hold(conn, "GLOVE-CO")
    apply_supplierhold_schema(conn)
    apply_supplierhold_schema(conn)  # second apply is a no-op
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    created = supplierhold.place_hold(conn, "glove-co", "Gloves split")
    assert created["supplier_code"] == "GLOVE-CO"


def test_place_canonicalises_and_audits(sconn: sqlite3.Connection) -> None:
    created = _hold(
        sconn,
        category="contamination",
        severity="critical",
        note="Batch  1042",
        review_by="2027-01-15",
    )
    assert created["supplier_code"] == "GLOVE-CO"
    assert created["category"] == "contamination"
    assert created["severity"] == "critical"
    assert created["reason"] == "Nitrile gloves split on arrival"
    assert created["note"] == "Batch 1042"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = sconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'supplier_quality_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("supplier_hold.placed", f"GLOVE-CO/{created['id']}")
    ]


def test_one_active_hold_per_supplier(sconn: sqlite3.Connection) -> None:
    first = _hold(sconn)
    with pytest.raises(ConflictError, match="already has active quality hold"):
        _hold(sconn, reason="Certificates expired")
    other = _hold(sconn, supplier="FILM-CO")
    assert other["supplier_code"] == "FILM-CO"
    supplierhold.release_hold(sconn, first["id"], actor="qa")
    replacement = _hold(sconn, reason="Audit findings open")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in supplierhold.list_holds(sconn, supplier_code="glove-co")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(sconn: sqlite3.Connection) -> None:
    assert supplierhold.check_supplier_hold(sconn, "GLOVE-CO") == {
        "supplier_code": "GLOVE-CO",
        "on_hold": False,
        "hold": None,
    }
    supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    created = _hold(sconn, category="contamination", severity="critical")
    checked = supplierhold.check_supplier_hold(sconn, "glove-co")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical contamination quality hold"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    supplierhold.release_hold(sconn, created["id"])
    assert supplierhold.check_supplier_hold(sconn, "GLOVE-CO")["on_hold"] is False
    supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    with pytest.raises(NotFoundError, match="supplier"):
        supplierhold.check_supplier_hold(sconn, "NOPE-CO")


def test_update_and_release_lifecycle(sconn: sqlite3.Connection) -> None:
    created = _hold(sconn, category="contamination", note="Batch 1042", review_by="2027-01-15")
    unchanged = supplierhold.update_hold(
        sconn, created["id"], reason="Nitrile gloves split on arrival"
    )
    assert unchanged["changed"] == []
    moved = supplierhold.update_hold(
        sconn,
        created["id"],
        note="",
        category="audit",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = supplierhold.release_hold(
        sconn, created["id"], note="Replacement  batch passed inspection", actor="qa"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Replacement batch passed inspection"
    assert released["released_by"] == "qa"
    again = supplierhold.release_hold(sconn, created["id"], actor="qa")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        supplierhold.update_hold(sconn, created["id"], reason="Again")
    audit = sconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'supplier_quality_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "supplier_hold.placed",
        "supplier_hold.updated",
        "supplier_hold.released",
    ]


def test_validation_and_supplier_state(sconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="supplier hold reason"):
            _hold(sconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="supplier hold note"):
        _hold(sconn, note="x" * 201)
    with pytest.raises(ValidationError, match="supplier hold category"):
        _hold(sconn, category="spooky")
    with pytest.raises(ValidationError, match="supplier hold severity"):
        _hold(sconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(sconn, review_by="15/01/2027")
    with pytest.raises(NotFoundError, match="supplier"):
        _hold(sconn, supplier="NOPE-CO")
    purchasing.set_supplier_status(sconn, "FILM-CO", status="closed")
    with pytest.raises(StateError, match="closed"):
        _hold(sconn, supplier="FILM-CO")
    with pytest.raises(ValidationError, match="supplier hold id"):
        supplierhold.get_hold(sconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="supplier quality hold"):
        supplierhold.get_hold(sconn, 999)


def test_list_filters(sconn: sqlite3.Connection) -> None:
    first = _hold(sconn, category="contamination", severity="critical")
    _hold(sconn, supplier="FILM-CO", category="documentation", severity="minor")
    supplierhold.release_hold(sconn, first["id"])
    assert [hold["supplier_code"] for hold in supplierhold.list_holds(sconn)] == [
        "FILM-CO",
        "GLOVE-CO",
    ]
    assert [hold["supplier_code"] for hold in supplierhold.list_holds(sconn, status="active")] == [
        "FILM-CO"
    ]
    assert [
        hold["supplier_code"] for hold in supplierhold.list_holds(sconn, category="contamination")
    ] == ["GLOVE-CO"]
    assert [hold["supplier_code"] for hold in supplierhold.list_holds(sconn, severity="minor")] == [
        "FILM-CO"
    ]
    assert [
        hold["supplier_code"] for hold in supplierhold.list_holds(sconn, supplier_code="glove-co")
    ] == ["GLOVE-CO"]
    with pytest.raises(ValidationError, match="supplier hold status"):
        supplierhold.list_holds(sconn, status="pending")


def test_corrupt_rows_fail_closed(sconn: sqlite3.Connection) -> None:
    created = _hold(sconn)
    sconn.execute(
        "UPDATE supplier_quality_holds SET reason = 'Nitrile  gloves split on arrival' "
        "WHERE id = ?",
        (created["id"],),
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.get_hold(sconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    sconn.execute(
        "UPDATE supplier_quality_holds SET reason = 'Nitrile gloves split on arrival', "
        "supplier_code = 'NOPE-CO' WHERE id = ?",
        (created["id"],),
    )
    sconn.commit()
    with pytest.raises(NotFoundError, match="supplier"):
        supplierhold.get_hold(sconn, created["id"])
    released = supplierhold.release_hold(sconn, created["id"], actor="qa")
    assert released["status"] == "released"
