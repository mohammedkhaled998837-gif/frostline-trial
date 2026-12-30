"""Service tests for the customer credit-hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import catalog, credithold
from frostline.credithold_schema import apply_credithold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_credithold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    customer: str = "ACME",
    reason: str = "Invoices  60 days overdue",
    **kwargs: object,
) -> dict:
    return credithold.place_hold(
        conn,
        customer,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS customer_credit_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="credit hold table is missing"):
        credithold.place_hold(conn, "ACME", "Overdue")
    # The order-side refusal tolerates the missing table.
    credithold.refuse_if_on_credit_hold(conn, "ACME")
    apply_credithold_schema(conn)
    apply_credithold_schema(conn)  # second apply is a no-op
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    created = credithold.place_hold(conn, "acme", "Overdue")
    assert created["customer_code"] == "ACME"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Chased  twice", exposure_cents=1_250_000)
    assert created["customer_code"] == "ACME"
    assert created["reason"] == "Invoices 60 days overdue"
    assert created["note"] == "Chased twice"
    assert created["exposure_cents"] == 1_250_000
    assert created["exposure"] == "USD 12500.00"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'customer_credit_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("credit_hold.placed", f"ACME/{created['id']}")
    ]


def test_one_active_hold_per_customer(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active credit hold"):
        _hold(hconn, reason="Bounced payment")
    other = _hold(hconn, customer="BETA")
    assert other["customer_code"] == "BETA"
    credithold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Limit review")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in credithold.list_holds(hconn, customer_code="acme")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert credithold.check_credit_hold(hconn, "ACME") == {
        "customer_code": "ACME",
        "on_hold": False,
        "hold": None,
    }
    credithold.refuse_if_on_credit_hold(hconn, "ACME")
    created = _hold(hconn)
    checked = credithold.check_credit_hold(hconn, "acme")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="is on credit hold"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    credithold.release_hold(hconn, created["id"])
    assert credithold.check_credit_hold(hconn, "ACME")["on_hold"] is False
    credithold.refuse_if_on_credit_hold(hconn, "ACME")
    with pytest.raises(NotFoundError, match="customer"):
        credithold.check_credit_hold(hconn, "GAMMA")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Chased twice", exposure_cents=500_000)
    unchanged = credithold.update_hold(hconn, created["id"], reason="Invoices 60 days overdue")
    assert unchanged["changed"] == []
    moved = credithold.update_hold(hconn, created["id"], note="", exposure_cents=900_000)
    assert moved["changed"] == ["note", "exposure_cents"]
    assert moved["note"] == ""
    released = credithold.release_hold(hconn, created["id"], note="Paid  in full", actor="ops")
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Paid in full"
    assert released["released_by"] == "ops"
    again = credithold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        credithold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'customer_credit_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "credit_hold.placed",
        "credit_hold.updated",
        "credit_hold.released",
    ]


def test_validation_and_customer_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="credit hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="credit hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="exposure"):
        _hold(hconn, exposure_cents=-1)
    with pytest.raises(ValidationError, match="exposure"):
        _hold(hconn, exposure_cents=True)
    with pytest.raises(NotFoundError, match="customer"):
        _hold(hconn, customer="GAMMA")
    catalog.set_customer_status(hconn, "BETA", "closed")
    with pytest.raises(StateError, match="closed"):
        _hold(hconn, customer="BETA")
    with pytest.raises(ValidationError, match="credit hold id"):
        credithold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="credit hold"):
        credithold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    _hold(hconn, customer="BETA")
    credithold.release_hold(hconn, first["id"])
    assert [hold["customer_code"] for hold in credithold.list_holds(hconn)] == ["BETA", "ACME"]
    assert [hold["customer_code"] for hold in credithold.list_holds(hconn, status="active")] == [
        "BETA"
    ]
    assert [
        hold["customer_code"] for hold in credithold.list_holds(hconn, customer_code="acme")
    ] == ["ACME"]
    with pytest.raises(ValidationError, match="credit hold status"):
        credithold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Invoices  60 days overdue' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.check_credit_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Invoices 60 days overdue', "
        "customer_code = 'GAMMA' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="customer"):
        credithold.get_hold(hconn, created["id"])
    released = credithold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
