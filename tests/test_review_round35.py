"""Adversarial review tests for the customer credit-hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import catalog, credithold
from frostline.credithold_schema import apply_credithold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_credithold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    yield conn


def _hold(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return credithold.place_hold(
        conn,
        "ACME",
        "Invoices 60 days overdue",
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_update_fields_judged_before_stored_state(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    credithold.release_hold(hconn, created["id"], actor="ops")
    # A released hold cannot change, but the caller's own bad field
    # is a validation error, not masked by the stored state.
    with pytest.raises(ValidationError, match="credit hold reason"):
        credithold.update_hold(hconn, created["id"], reason="Bad\u202ereason")
    with pytest.raises(ValidationError, match="exposure"):
        credithold.update_hold(hconn, 999, exposure_cents=-1)
    # A corrupt stored row must not mask a bad note either.
    second = credithold.place_hold(hconn, "BETA", "Bounced payment", actor="ops")
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Bounced  payment' WHERE id = ?",
        (second["id"],),
    )
    hconn.commit()
    with pytest.raises(ValidationError, match="credit hold note"):
        credithold.update_hold(hconn, second["id"], note="x" * 201)
    # Repair the corrupt row: every stored row is judged before a
    # write, so leaving it would mask the state judgement below
    # with its incoherence instead.
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Bounced payment' WHERE id = ?",
        (second["id"],),
    )
    hconn.commit()
    # Valid fields still reach the stored-state judgement.
    with pytest.raises(StateError, match="released and cannot change"):
        credithold.update_hold(hconn, created["id"], reason="Again")


def test_refusal_judges_code_before_missing_table_tolerance(
    hconn: sqlite3.Connection,
) -> None:
    hconn.execute("DROP TABLE customer_credit_holds")
    hconn.commit()
    # A pre-migration database trades as before for a real code...
    credithold.refuse_if_on_credit_hold(hconn, "acme")
    # ...but a lookalike or non-text code is judged, not waved past.
    with pytest.raises(ValidationError, match="customer code"):
        credithold.refuse_if_on_credit_hold(hconn, "ACM\u212a")
    with pytest.raises(ValidationError, match="customer code"):
        credithold.refuse_if_on_credit_hold(hconn, None)  # type: ignore[arg-type]


def test_stored_calendar_edge_and_blob_rows_fail_closed(
    hconn: sqlite3.Connection,
) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE customer_credit_holds SET created_at = ?, updated_at = ? WHERE id = ?",
        ("9999-12-31T23:00:00-02:00", "9999-12-31T23:00:00-02:00", created["id"]),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.get_hold(hconn, created["id"])
    hconn.execute(
        "UPDATE customer_credit_holds SET created_at = '2026-01-01T00:00:00Z', "
        "updated_at = '2026-01-01T00:00:00Z', reason = ? WHERE id = ?",
        (sqlite3.Binary(b"Overdue"), created["id"]),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.check_credit_hold(hconn, "ACME")
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Overdue', created_by = ? WHERE id = ?",
        (sqlite3.Binary(b"ops"), created["id"]),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    # A non-positive stored id is not a real hold anyone can address.
    hconn.execute(
        "INSERT INTO customer_credit_holds (id, customer_code, reason, status, "
        "created_at, created_by, updated_at, updated_by) VALUES "
        "(-5, 'BETA', 'Overdue', 'active', '2026-01-01T00:00:00Z', 'ops', "
        "'2026-01-01T00:00:00Z', 'ops')"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.list_holds(hconn)


def test_hostile_and_genuine_text(hconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="credit hold reason"):
        credithold.place_hold(hconn, "ACME", "Bad\u212a reason")
    with pytest.raises(ValidationError, match="credit hold reason"):
        credithold.place_hold(hconn, "ACME", "Over\u200bdue")
    created = credithold.place_hold(hconn, "ACME", "فواتير متأخرة", actor="ops")
    assert created["reason"] == "فواتير متأخرة"
    # A hostile actor is refused even on a no-op update and re-release.
    with pytest.raises(ValidationError, match="actor"):
        credithold.update_hold(hconn, created["id"], actor="op\u202es")
    credithold.release_hold(hconn, created["id"], actor="ops")
    with pytest.raises(ValidationError, match="actor"):
        credithold.release_hold(hconn, created["id"], actor="op\u202es")


def test_two_active_set_incoherent_and_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    created = _hold(hconn)
    hconn.execute("DROP INDEX idx_customer_credit_holds_active_identity")
    hconn.execute(
        "INSERT INTO customer_credit_holds (customer_code, reason, status, "
        "created_at, created_by, updated_at, updated_by) VALUES "
        "('ACME', 'Limit review', 'active', '2026-01-01T00:00:00Z', 'ops', "
        "'2026-01-01T00:00:00Z', 'ops')"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.check_credit_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    # Releasing judges only the hold itself, so it stays the repair
    # path; afterwards the remaining active hold answers normally.
    released = credithold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
    checked = credithold.check_credit_hold(hconn, "ACME")
    assert checked["on_hold"] is True
    assert checked["hold"]["reason"] == "Limit review"
    # An orphan hold still blocks credit work and can be released,
    # even though reads refuse the unknown customer.
    hconn.execute(
        "UPDATE customer_credit_holds SET customer_code = 'GAMMA' WHERE reason = 'Limit review'"
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="customer"):
        credithold.check_credit_hold(hconn, "GAMMA")
    with pytest.raises(StateError, match="is on credit hold"):
        credithold.refuse_if_on_credit_hold(hconn, "GAMMA")
