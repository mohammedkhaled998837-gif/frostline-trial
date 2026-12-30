"""Service tests for the customer hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import catalog, customerhold
from frostline.customerhold_schema import apply_customerhold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_customerhold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="GLOBEX", name="Globex Retail", billing_terms_days=30)
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    customer: str = "ACME",
    reason: str = "Export  licence under review",
    **kwargs: object,
) -> dict:
    return customerhold.place_hold(
        conn,
        customer,
        reason,
        actor="compliance",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS customer_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="customer hold table is missing"):
        customerhold.place_hold(conn, "ACME", "Export licence under review")
    # The service-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    customerhold.refuse_if_customer_held(conn, "ACME")
    with pytest.raises(ValidationError, match="customer code"):
        customerhold.refuse_if_customer_held(conn, "AC\u212aME")
    apply_customerhold_schema(conn)
    apply_customerhold_schema(conn)  # second apply is a no-op
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    created = customerhold.place_hold(conn, "acme", "Export licence under review")
    assert created["customer_code"] == "ACME"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="documentation",
        severity="critical",
        note="Licence  copy on file",
        review_by="2027-01-15",
    )
    assert created["customer_code"] == "ACME"
    assert created["category"] == "documentation"
    assert created["severity"] == "critical"
    assert created["reason"] == "Export licence under review"
    assert created["note"] == "Licence copy on file"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'customer_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("customer_hold.placed", f"ACME/{created['id']}")
    ]


def test_one_active_hold_per_customer(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active service hold"):
        _hold(hconn, reason="Paperwork missing")
    other = _hold(hconn, customer="GLOBEX")
    assert other["customer_code"] == "GLOBEX"
    customerhold.release_hold(hconn, first["id"], actor="compliance")
    replacement = _hold(hconn, reason="Paperwork missing")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in customerhold.list_holds(hconn, customer_code="acme")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert customerhold.check_customer_hold(hconn, "ACME") == {
        "customer_code": "ACME",
        "on_hold": False,
        "hold": None,
    }
    customerhold.refuse_if_customer_held(hconn, "ACME")
    created = _hold(hconn, category="dispute", severity="critical")
    checked = customerhold.check_customer_hold(hconn, "acme")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical dispute service hold"):
        customerhold.refuse_if_customer_held(hconn, "ACME")
    customerhold.release_hold(hconn, created["id"])
    assert customerhold.check_customer_hold(hconn, "ACME")["on_hold"] is False
    customerhold.refuse_if_customer_held(hconn, "ACME")
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.check_customer_hold(hconn, "INITECH")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Licence copy", review_by="2027-01-15")
    unchanged = customerhold.update_hold(hconn, created["id"], reason="Export licence under review")
    assert unchanged["changed"] == []
    moved = customerhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="dispute",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = customerhold.release_hold(
        hconn, created["id"], note="Licence  confirmed in date", actor="compliance"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Licence confirmed in date"
    assert released["released_by"] == "compliance"
    again = customerhold.release_hold(hconn, created["id"], actor="compliance")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        customerhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'customer_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "customer_hold.placed",
        "customer_hold.updated",
        "customer_hold.released",
    ]


def test_validation_and_customer_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="customer hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="customer hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="customer hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="customer hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="customer"):
        _hold(hconn, customer="INITECH")
    # A customer already suspended may still be fenced off.
    catalog.set_customer_status(hconn, "GLOBEX", "suspended")
    assert _hold(hconn, customer="GLOBEX")["status"] == "active"
    catalog.set_customer_status(hconn, "ACME", "closed")
    with pytest.raises(StateError, match="closed"):
        _hold(hconn)
    with pytest.raises(ValidationError, match="customer hold id"):
        customerhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="customer hold"):
        customerhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="dispute", severity="critical")
    _hold(hconn, customer="GLOBEX", category="quality", severity="minor")
    customerhold.release_hold(hconn, first["id"])
    assert [hold["customer_code"] for hold in customerhold.list_holds(hconn)] == [
        "GLOBEX",
        "ACME",
    ]
    assert [hold["customer_code"] for hold in customerhold.list_holds(hconn, status="active")] == [
        "GLOBEX"
    ]
    assert [
        hold["customer_code"] for hold in customerhold.list_holds(hconn, category="dispute")
    ] == ["ACME"]
    assert [hold["customer_code"] for hold in customerhold.list_holds(hconn, severity="minor")] == [
        "GLOBEX"
    ]
    assert [
        hold["customer_code"] for hold in customerhold.list_holds(hconn, customer_code="acme")
    ] == ["ACME"]
    with pytest.raises(ValidationError, match="customer hold status"):
        customerhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE customer_holds SET reason = 'Export  licence under review' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        customerhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        customerhold.check_customer_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="incoherent"):
        customerhold.refuse_if_customer_held(hconn, "ACME")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE customer_holds SET reason = 'Export licence under review', "
        "customer_code = 'INITECH' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.get_hold(hconn, created["id"])
    released = customerhold.release_hold(hconn, created["id"], actor="compliance")
    assert released["status"] == "released"
