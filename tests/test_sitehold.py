"""Service tests for the site hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import sitehold, sites
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.sitehold_schema import apply_sitehold_schema
from frostline.sites_schema import apply_migration_3


def _site(conn: sqlite3.Connection, code: str = "NORTH") -> None:
    sites.create_site(conn, code=code, name=f"{code.title()} cold store")


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_migration_3(conn)
    apply_sitehold_schema(conn)
    _site(conn)
    _site(conn, "SOUTH")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    site: str = "NORTH",
    reason: str = "Roof  leak over chamber row",
    **kwargs: object,
) -> dict:
    return sitehold.place_hold(
        conn,
        site,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    apply_migration_3(conn)
    conn.execute("DROP TABLE IF EXISTS site_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="site hold table is missing"):
        sitehold.place_hold(conn, "NORTH", "Roof leak over chamber row")
    # The operations-side refusal tolerates the missing table,
    # but still judges the code it was handed.
    sitehold.refuse_if_site_held(conn, "NORTH")
    with pytest.raises(ValidationError, match="site code"):
        sitehold.refuse_if_site_held(conn, "NORTH-\u212a")
    apply_sitehold_schema(conn)
    apply_sitehold_schema(conn)  # second apply is a no-op
    _site(conn)
    created = sitehold.place_hold(conn, "north", "Roof leak over chamber row")
    assert created["site_code"] == "NORTH"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="maintenance",
        severity="critical",
        note="Yard  gate locked",
        review_by="2027-01-15",
    )
    assert created["site_code"] == "NORTH"
    assert created["category"] == "maintenance"
    assert created["severity"] == "critical"
    assert created["reason"] == "Roof leak over chamber row"
    assert created["note"] == "Yard gate locked"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'site_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("site_hold.placed", f"NORTH/{created['id']}")
    ]


def test_one_active_hold_per_site(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active operations hold"):
        _hold(hconn, reason="Dock leveller failed")
    other = _hold(hconn, site="SOUTH")
    assert other["site_code"] == "SOUTH"
    sitehold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Dock leveller failed")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in sitehold.list_holds(hconn, site_code="north")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert sitehold.check_site_hold(hconn, "NORTH") == {
        "site_code": "NORTH",
        "on_hold": False,
        "hold": None,
    }
    sitehold.refuse_if_site_held(hconn, "NORTH")
    created = _hold(hconn, category="maintenance", severity="critical")
    checked = sitehold.check_site_hold(hconn, "north")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical maintenance operations hold"):
        sitehold.refuse_if_site_held(hconn, "NORTH")
    sitehold.release_hold(hconn, created["id"])
    assert sitehold.check_site_hold(hconn, "NORTH")["on_hold"] is False
    sitehold.refuse_if_site_held(hconn, "NORTH")
    with pytest.raises(NotFoundError, match="site"):
        sitehold.check_site_hold(hconn, "EAST")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Yard gate locked", review_by="2027-01-15")
    unchanged = sitehold.update_hold(hconn, created["id"], reason="Roof leak over chamber row")
    assert unchanged["changed"] == []
    moved = sitehold.update_hold(
        hconn,
        created["id"],
        note="",
        category="regulatory",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = sitehold.release_hold(
        hconn, created["id"], note="Roof  repaired and inspected", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Roof repaired and inspected"
    assert released["released_by"] == "ops"
    again = sitehold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        sitehold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'site_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "site_hold.placed",
        "site_hold.updated",
        "site_hold.released",
    ]


def test_validation_and_site_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="site hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="site hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="site hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="site hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="site"):
        _hold(hconn, site="EAST")
    # An inactive site may still be held; a closed one may not.
    sites.set_site_status(hconn, "SOUTH", "inactive")
    held = _hold(hconn, site="SOUTH")
    assert held["status"] == "active"
    sitehold.release_hold(hconn, held["id"])
    sites.set_site_status(hconn, "SOUTH", "closed")
    with pytest.raises(StateError, match="closed"):
        _hold(hconn, site="SOUTH")
    with pytest.raises(ValidationError, match="site hold id"):
        sitehold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="site hold"):
        sitehold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="maintenance", severity="critical")
    _hold(hconn, site="SOUTH", category="contamination", severity="minor")
    sitehold.release_hold(hconn, first["id"])
    assert [hold["site_code"] for hold in sitehold.list_holds(hconn)] == ["SOUTH", "NORTH"]
    assert [hold["site_code"] for hold in sitehold.list_holds(hconn, status="active")] == ["SOUTH"]
    assert [hold["site_code"] for hold in sitehold.list_holds(hconn, category="maintenance")] == [
        "NORTH"
    ]
    assert [hold["site_code"] for hold in sitehold.list_holds(hconn, severity="minor")] == ["SOUTH"]
    assert [hold["site_code"] for hold in sitehold.list_holds(hconn, site_code="north")] == [
        "NORTH"
    ]
    with pytest.raises(ValidationError, match="site hold status"):
        sitehold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE site_holds SET reason = 'Roof  leak over chamber row' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.check_site_hold(hconn, "NORTH")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.refuse_if_site_held(hconn, "NORTH")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE site_holds SET reason = 'Roof leak over chamber row', site_code = 'EAST' "
        "WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="site"):
        sitehold.get_hold(hconn, created["id"])
    released = sitehold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
