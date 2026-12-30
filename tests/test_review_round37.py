"""Adversarial review of the supplier quality-hold register (round 37)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import purchasing, supplierhold
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.supplierhold_schema import apply_supplierhold_schema


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_supplierhold_schema(conn)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    yield conn


def _hold(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return supplierhold.place_hold(
        conn,
        "GLOVE-CO",
        "Nitrile gloves split on arrival",
        actor="qa",
        **kwargs,  # type: ignore[arg-type]
    )


def test_lowercase_register_code_is_incoherent_not_adopted(
    sconn: sqlite3.Connection,
) -> None:
    hold = _hold(sconn)
    # Supplier codes are stored canonical upper-case; only a
    # hand-restored register row can carry a lower-case code, and
    # purchasing itself then reports the supplier not found. The
    # hold register matched it through COLLATE NOCASE and adopted
    # it, so a hold could be placed and read for a supplier the
    # register does not canonically hold.
    sconn.execute("UPDATE suppliers SET code = 'glove-co'")
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.get_hold(sconn, hold["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.list_holds(sconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.update_hold(sconn, hold["id"], reason="Again", actor="qa")
    # The purchasing guard does not consult the register, so the
    # active hold still fences the supplier, and releasing stays
    # open as the repair path.
    with pytest.raises(StateError, match="quality hold"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    released = supplierhold.release_hold(sconn, hold["id"], actor="qa")
    assert released["status"] == "released"
    # Placing a fresh hold against the non-canonical register row
    # is refused too, rather than adopting it a second time.
    with pytest.raises(DatabaseError, match="incoherent"):
        _hold(sconn)


def test_two_active_holds_release_is_the_repair_path(sconn: sqlite3.Connection) -> None:
    first = _hold(sconn)
    # Only a hand-restored row can make two active holds: drop the
    # partial unique index and insert the twin directly.
    sconn.execute("DROP INDEX idx_supplier_quality_holds_active_identity")
    sconn.execute(
        "INSERT INTO supplier_quality_holds (supplier_code, category, severity, reason, "
        "status, created_at, created_by, updated_at, updated_by) "
        "VALUES ('GLOVE-CO', 'audit', 'minor', 'Audit findings open', 'active', "
        "'2026-12-27T00:00:00Z', 'qa', '2026-12-27T00:00:00Z', 'qa')"
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        supplierhold.get_hold(sconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
    # Releasing judges only the hold being released, so the set can
    # be repaired instead of the supplier being stuck forever.
    released = supplierhold.release_hold(sconn, first["id"], actor="qa")
    assert released["status"] == "released"
    checked = supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
    assert checked["on_hold"] is True
    assert checked["hold"]["reason"] == "Audit findings open"


def test_orphan_hold_blocks_orders_and_releases(sconn: sqlite3.Connection) -> None:
    hold = _hold(sconn)
    sconn.execute("DELETE FROM suppliers WHERE code = 'GLOVE-CO'")
    sconn.commit()
    # Reads refuse the unknown supplier, but the purchasing guard
    # still blocks on the orphan hold and release stays open.
    with pytest.raises(NotFoundError):
        supplierhold.get_hold(sconn, hold["id"])
    with pytest.raises(StateError, match="quality hold"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    released = supplierhold.release_hold(sconn, hold["id"], actor="qa")
    assert released["status"] == "released"
    supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")


def test_stored_corruption_fails_closed_every_door(sconn: sqlite3.Connection) -> None:
    hold = _hold(sconn, review_by="2027-01-15")
    # A basic-format review date, a blob reason, and release stamps
    # on an active hold are all shapes the service never stores;
    # every door must judge them incoherent, none may crash raw or
    # wave the supplier through.
    for column, value in (
        ("review_by", "20270115"),
        ("reason", sqlite3.Binary(b"Split")),
        ("release_note", "Already released"),
    ):
        sconn.execute(
            f"UPDATE supplier_quality_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        sconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            supplierhold.get_hold(sconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            supplierhold.list_holds(sconn)
        with pytest.raises(DatabaseError, match="incoherent"):
            supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
        with pytest.raises(DatabaseError, match="incoherent"):
            supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
        sconn.execute(
            "UPDATE supplier_quality_holds SET review_by = '2027-01-15', "
            "reason = 'Nitrile gloves split on arrival', release_note = '' WHERE id = ?",
            (hold["id"],),
        )
        sconn.commit()
    assert supplierhold.check_supplier_hold(sconn, "GLOVE-CO")["on_hold"] is True


def test_caller_fields_and_hostile_wording_guards(sconn: sqlite3.Connection) -> None:
    hold = _hold(sconn)
    # Invisible padding and lookalikes are refused; genuine
    # non-ASCII wording records.
    with pytest.raises(ValidationError):
        supplierhold.update_hold(sconn, hold["id"], reason="Nitrile\u200bgloves", actor="qa")
    with pytest.raises(ValidationError):
        supplierhold.update_hold(sconn, hold["id"], reason="\u212aelvin sign", actor="qa")
    shown = supplierhold.update_hold(sconn, hold["id"], reason="قفازات ممزقة", actor="qa")
    assert shown["reason"] == "قفازات ممزقة"
    # The caller's fields are judged before stored state, so a bad
    # severity surfaces as validation even on a missing hold, and a
    # hostile release note even before the hold is looked up.
    with pytest.raises(ValidationError, match="supplier hold severity"):
        supplierhold.update_hold(sconn, 999, severity="huge", actor="qa")
    with pytest.raises(ValidationError, match="release note"):
        supplierhold.release_hold(sconn, 999, note="Bad\u202enote", actor="qa")
    # A hostile actor is refused even on a no-op update and on
    # re-release, before anything is written.
    with pytest.raises(ValidationError):
        supplierhold.update_hold(sconn, hold["id"], actor="q\u200ba")
    supplierhold.release_hold(sconn, hold["id"], actor="qa")
    with pytest.raises(ValidationError):
        supplierhold.release_hold(sconn, hold["id"], actor="q\u200ba")
    # A lookalike supplier code cannot slip past the purchasing
    # guard on a pre-migration database with no hold table.
    sconn.execute("DROP TABLE supplier_quality_holds")
    sconn.commit()
    with pytest.raises(ValidationError, match="supplier code"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-C\u212a")
    supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
