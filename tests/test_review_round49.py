"""Adversarial review of the credit/quarantine hold-head adoption (round 49).

Round 71 moved both registers onto the shared hold-register head.
These pins hold the adoption to the pre-refactor contract -- exact
wording, audit detail, changed-field order, caller-field judgement
order -- plus the deliberate tightening that a non-canonical
register code now fails closed, and the fail-closed doctrine that a
corrupt stored hold must not vanish from check, placing, or the
refusal fence.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import catalog, credithold, locations, quarantine
from frostline.credithold_schema import apply_credithold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    StateError,
    ValidationError,
)
from frostline.quarantine_schema import apply_quarantine_schema
from helpers import seed_chamber


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_credithold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    yield conn


@pytest.fixture()
def qconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_quarantine_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    yield conn


def _audit_detail(conn: sqlite3.Connection, entity: str, action: str) -> dict:
    row = conn.execute(
        "SELECT detail FROM audit_log WHERE entity = ? AND action = ? ORDER BY id DESC",
        (entity, action),
    ).fetchone()
    assert row is not None
    return json.loads(row["detail"])


def test_credit_wording_and_audit_detail_unchanged(hconn: sqlite3.Connection) -> None:
    created = credithold.place_hold(
        hconn, "ACME", "Overdue", note="Chased", exposure_cents=500, actor="ops"
    )
    assert _audit_detail(hconn, "customer_credit_hold", "credit_hold.placed") == {
        "customer_code": "ACME",
        "reason": "Overdue",
        "note": "Chased",
        "exposure_cents": 500,
    }
    with pytest.raises(ConflictError) as caught:
        credithold.place_hold(hconn, "ACME", "Bounced")
    assert str(caught.value) == (
        f"customer ACME already has active credit hold {created['id']} "
        f"since {created['created_at']} (Overdue)"
    )
    moved = credithold.update_hold(
        hconn, created["id"], exposure_cents=700, note="Called", reason="Still overdue"
    )
    assert moved["changed"] == ["reason", "note", "exposure_cents"]
    assert _audit_detail(hconn, "customer_credit_hold", "credit_hold.updated") == {
        "customer_code": "ACME",
        "changed": ["reason", "note", "exposure_cents"],
    }
    catalog.set_customer_status(hconn, "BETA", "closed")
    with pytest.raises(StateError) as blocked:
        credithold.place_hold(hconn, "BETA", "Overdue")
    assert str(blocked.value) == "customer BETA is closed and takes no new credit hold"
    credithold.release_hold(hconn, created["id"], actor="ops")
    with pytest.raises(StateError) as released:
        credithold.update_hold(hconn, created["id"], reason="Again")
    assert str(released.value) == (
        f"customer credit hold {created['id']} is released and cannot change"
    )


def test_quarantine_wording_and_audit_detail_unchanged(qconn: sqlite3.Connection) -> None:
    created = quarantine.place_hold(
        qconn, "A-01-2", "Pest droppings", zone_kind="pest", note="Bay 4", actor="ops"
    )
    assert _audit_detail(qconn, "location_quarantine_hold", "quarantine.placed") == {
        "location_code": "A-01-2",
        "zone_kind": "pest",
        "reason": "Pest droppings",
        "note": "Bay 4",
        "review_by": "",
    }
    with pytest.raises(ConflictError) as caught:
        quarantine.place_hold(qconn, "A-01-2", "More droppings")
    assert str(caught.value) == (
        f"location A-01-2 already has active quarantine hold {created['id']} "
        f"since {created['created_at']} (Pest droppings)"
    )
    moved = quarantine.update_hold(
        qconn, created["id"], review_by="2027-01-15", zone_kind="quality", reason="Recheck"
    )
    assert moved["changed"] == ["zone_kind", "reason", "review_by"]
    assert _audit_detail(qconn, "location_quarantine_hold", "quarantine.updated") == {
        "location_code": "A-01-2",
        "changed": ["zone_kind", "reason", "review_by"],
    }
    locations.update_location(qconn, "A-01-3", status="decommissioned")
    with pytest.raises(StateError) as blocked:
        quarantine.place_hold(qconn, "A-01-3", "Pest droppings")
    assert str(blocked.value) == "location A-01-3 is decommissioned and takes no new hold"


def test_update_fields_judged_in_signature_order(qconn: sqlite3.Connection) -> None:
    created = quarantine.place_hold(qconn, "A-01-2", "Pest droppings", actor="ops")
    # Reason precedes zone_kind in the signature, so a call bad in
    # both names the reason, as it did before the head adoption.
    with pytest.raises(ValidationError, match="quarantine reason"):
        quarantine.update_hold(qconn, created["id"], reason="", zone_kind="bogus")
    with pytest.raises(ValidationError, match="quarantine note"):
        quarantine.update_hold(qconn, created["id"], note="x" * 201, zone_kind="bogus")


def test_two_active_holds_wording(hconn: sqlite3.Connection, qconn: sqlite3.Connection) -> None:
    first = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    hconn.execute("DROP INDEX idx_customer_credit_holds_active_identity")
    hconn.execute(
        "INSERT INTO customer_credit_holds (customer_code, reason, note, exposure_cents, "
        "status, created_at, created_by, updated_at, updated_by) VALUES "
        "('ACME', 'Bounced', '', 0, 'active', ?, 'ops', ?, 'ops')",
        (first["created_at"], first["created_at"]),
    )
    hconn.commit()
    with pytest.raises(DatabaseError) as caught:
        credithold.list_holds(hconn)
    assert "customer ACME already has active hold" in str(caught.value)
    assert str(caught.value).startswith("customer credit hold row ")

    qfirst = quarantine.place_hold(qconn, "A-01-2", "Pest droppings", actor="ops")
    qconn.execute("DROP INDEX idx_location_quarantine_holds_active_identity")
    qconn.execute(
        "INSERT INTO location_quarantine_holds (location_code, zone_kind, reason, note, "
        "review_by, status, created_at, created_by, updated_at, updated_by) VALUES "
        "('A-01-2', 'pest', 'More', '', '', 'active', ?, 'ops', ?, 'ops')",
        (qfirst["created_at"], qfirst["created_at"]),
    )
    qconn.commit()
    with pytest.raises(DatabaseError) as qcaught:
        quarantine.check_quarantine(qconn, "A-01-2")
    assert "location A-01-2 already has active hold" in str(qcaught.value)
    assert str(qcaught.value).startswith("location quarantine hold row ")


def test_noncanonical_register_code_fails_closed(hconn: sqlite3.Connection) -> None:
    created = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    hconn.execute("UPDATE customers SET code = 'acme' WHERE code = 'ACME'")
    hconn.commit()
    # The deliberate round-71 tightening: every door that judges the
    # register fails closed on the lowercase row.
    with pytest.raises(DatabaseError, match="not canonical"):
        credithold.check_credit_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="not canonical"):
        credithold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="not canonical"):
        credithold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="not canonical"):
        credithold.update_hold(hconn, created["id"], reason="Again")
    # The refusal fence itself does not consult the register, so the
    # active hold still fences orders.
    with pytest.raises(StateError, match="is on credit hold"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    # Releasing stays open as the repair path.
    released = credithold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
    with pytest.raises(DatabaseError, match="not canonical"):
        credithold.place_hold(hconn, "ACME", "Overdue")


def test_noncanonical_location_code_fails_closed(qconn: sqlite3.Connection) -> None:
    created = quarantine.place_hold(qconn, "A-01-2", "Pest droppings", actor="ops")
    qconn.execute("UPDATE locations SET code = 'a-01-2' WHERE code = 'A-01-2'")
    qconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        quarantine.check_quarantine(qconn, "A-01-2")
    with pytest.raises(DatabaseError, match="not canonical"):
        quarantine.get_hold(qconn, created["id"])
    with pytest.raises(DatabaseError, match="not canonical"):
        quarantine.list_holds(qconn)
    with pytest.raises(StateError, match="under quality quarantine"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")
    released = quarantine.release_hold(qconn, created["id"], actor="ops")
    assert released["status"] == "released"


def test_register_case_fold_twins_fail_closed(hconn: sqlite3.Connection) -> None:
    hconn.execute(
        "INSERT INTO customers (code, name, email, phone, billing_terms_days, "
        "credit_limit_cents, status, created_at) SELECT 'acme', name, email, phone, "
        "billing_terms_days, credit_limit_cents, status, created_at "
        "FROM customers WHERE code = 'ACME'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="duplicate identity rows"):
        credithold.place_hold(hconn, "ACME", "Overdue")
    with pytest.raises(DatabaseError, match="duplicate identity rows"):
        credithold.check_credit_hold(hconn, "ACME")


def test_padded_hold_code_cannot_evade_fence(hconn: sqlite3.Connection) -> None:
    created = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    hconn.execute(
        "UPDATE customer_credit_holds SET customer_code = ' ACME' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    # A hand-restored padded code never matches through COLLATE
    # NOCASE; the corrupt row must fail closed everywhere, not
    # vanish from the fence while list calls it incoherent.
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.refuse_if_on_credit_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.check_credit_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.place_hold(hconn, "ACME", "Bounced")
    with pytest.raises(DatabaseError, match="incoherent"):
        credithold.list_holds(hconn)


def test_lookalike_hold_code_cannot_evade_fence(qconn: sqlite3.Connection) -> None:
    created = quarantine.place_hold(qconn, "A-01-2", "Pest droppings", actor="ops")
    qconn.execute(
        "UPDATE location_quarantine_holds SET location_code = 'A-01-2 ' WHERE id = ?",
        (created["id"],),
    )
    qconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.check_quarantine(qconn, "A-01-2")
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.place_hold(qconn, "A-01-2", "More droppings")


def test_released_orphan_history_poisons_list_until_registered(
    hconn: sqlite3.Connection,
) -> None:
    created = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    hconn.execute(
        "UPDATE customer_credit_holds SET customer_code = 'GAMMA' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    credithold.release_hold(hconn, created["id"], actor="ops")
    # Known shared-core residual, identical across registers: list
    # judges every grouped key against the register.
    with pytest.raises(Exception, match="customer"):
        credithold.list_holds(hconn)
    catalog.create_customer(hconn, code="GAMMA", name="Gamma Goods", billing_terms_days=30)
    assert [hold["id"] for hold in credithold.list_holds(hconn)] == [created["id"]]


def test_list_filters_judged_before_stored_rows(hconn: sqlite3.Connection) -> None:
    created = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    hconn.execute(
        "UPDATE customer_credit_holds SET reason = 'Over  due' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(ValidationError, match="credit hold status"):
        credithold.list_holds(hconn, status="pending")


def test_hostile_actor_judged_before_noop_release(hconn: sqlite3.Connection) -> None:
    created = credithold.place_hold(hconn, "ACME", "Overdue", actor="ops")
    credithold.release_hold(hconn, created["id"], actor="ops")
    before = hconn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
    with pytest.raises(ValidationError):
        credithold.release_hold(hconn, created["id"], actor="Bad\u202eactor")
    after = hconn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
    assert after == before
