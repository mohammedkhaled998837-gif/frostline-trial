"""Adversarial review of the site hold register (round 47)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import sitehold, sites
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.sitehold_schema import apply_sitehold_schema
from frostline.sites_schema import apply_migration_3


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_migration_3(conn)
    apply_sitehold_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    yield conn


def _hold(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return sitehold.place_hold(
        conn,
        "NORTH",
        "Roof leak over chamber row",
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_nontext_stored_fields_fail_closed_as_incoherent(
    hconn: sqlite3.Connection,
) -> None:
    # Blob or integer stored fields must read as an incoherent
    # row, never as caller-style validation or a clean value.
    # Category/severity shapes are staged with checks ignored,
    # the way a hand-restored file could carry them; review_by
    # 0 and an empty blob are the falsy shapes an ``or None``
    # shortcut would wave through.
    hold = _hold(hconn, review_by="2027-01-15")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    for column, value in (
        ("site_code", b"NORTH"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Roof leak over chamber row"),
        ("note", b"Yard gate locked"),
        ("review_by", 0),
        ("review_by", b""),
        ("created_by", b"ops"),
    ):
        hconn.execute(
            f"UPDATE site_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.list_holds(hconn)
        hconn.execute(
            f"UPDATE site_holds SET {column} = ? WHERE id = ?",
            (hold[column] if column != "note" else "", hold["id"]),
        )
        hconn.commit()
    hconn.execute("PRAGMA ignore_check_constraints = OFF")


def test_noncanonical_stored_code_cannot_evade_the_fence(
    hconn: sqlite3.Connection,
) -> None:
    # A hand-restored active hold whose code is padded or
    # lower-case never matches NORTH through COLLATE NOCASE
    # filtering alone; every stored row is judged, so the
    # fence, the check, placing, and listing all fail closed
    # instead of reporting the site clear.
    hold = _hold(hconn)
    for stored in ("north", " NORTH", "NORTH ", "NORTH\u212a"):
        hconn.execute("UPDATE site_holds SET site_code = ? WHERE id = ?", (stored, hold["id"]))
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.refuse_if_site_held(hconn, "NORTH")
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.check_site_hold(hconn, "NORTH")
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.place_hold(hconn, "SOUTH", "Dock leveller failed")
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehold.list_holds(hconn, site_code="SOUTH")


def test_register_incoherence_fails_closed(hconn: sqlite3.Connection) -> None:
    # Duplicate identity twins (the unique index is binary, so
    # a lower-case twin slips past it), a non-canonical
    # register code, and an unknown register status are
    # corruption, not a clean refusal or a missing site.
    hconn.execute(
        "INSERT INTO sites (code, name, timezone, city, country, status, created_at) "
        "VALUES ('north', 'Twin', 'UTC', '', '', 'active', '2026-12-27T00:00:00Z')"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        _hold(hconn)
    hconn.execute("DELETE FROM sites WHERE code = 'north'")
    hconn.execute("UPDATE sites SET code = 'north' WHERE code = 'NORTH'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        _hold(hconn)
    hconn.execute("UPDATE sites SET code = 'NORTH' WHERE code = 'north'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE sites SET status = 'mothballed' WHERE code = 'NORTH'")
    hconn.commit()
    hconn.execute("PRAGMA ignore_check_constraints = OFF")
    with pytest.raises(DatabaseError, match="incoherent"):
        _hold(hconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.check_site_hold(hconn, "NORTH")


def test_caller_fields_judged_before_stored_rows(
    hconn: sqlite3.Connection,
) -> None:
    # A bad caller field is a validation error even when the
    # hold is missing, released, or corrupt, and a hostile
    # actor is judged before any write, including no-ops.
    hold = _hold(hconn)
    sitehold.release_hold(hconn, hold["id"], actor="ops")
    with pytest.raises(ValidationError, match="site hold reason"):
        sitehold.update_hold(hconn, hold["id"], reason="Bad\u202ereason")
    with pytest.raises(ValidationError, match="site hold reason"):
        sitehold.update_hold(hconn, 999, reason="Bad\u202ereason")
    with pytest.raises(ValidationError, match="actor"):
        sitehold.release_hold(hconn, hold["id"], actor="Bad\u202eactor")
    active = sitehold.place_hold(hconn, "SOUTH", "Dock leveller failed", actor="ops")
    with pytest.raises(ValidationError, match="actor"):
        sitehold.update_hold(
            hconn, active["id"], reason="Dock leveller failed", actor="Bad\u202eactor"
        )
    audit = hconn.execute(
        "SELECT COUNT(*) AS n FROM audit_log WHERE entity = 'site_hold'"
    ).fetchone()
    assert audit["n"] == 3  # placed, released, placed; no-ops wrote nothing


def test_two_active_holds_are_incoherent(hconn: sqlite3.Connection) -> None:
    # Placing refuses a second active hold and the partial
    # unique index backs it; a hand-restored pair (index
    # dropped) is incoherent on every read path.
    hold = _hold(hconn)
    indexes = hconn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'site_holds'"
    ).fetchall()
    for row in indexes:
        hconn.execute(f"DROP INDEX IF EXISTS {row['name']}")
    hconn.execute(
        "INSERT INTO site_holds (site_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, updated_by) "
        "SELECT site_code, category, severity, reason, note, review_by, status, "
        "created_at, created_by, updated_at, updated_by FROM site_holds WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.check_site_hold(hconn, "NORTH")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.refuse_if_site_held(hconn, "NORTH")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehold.list_holds(hconn)


def test_closed_or_deleted_site_keeps_history_paths(
    hconn: sqlite3.Connection,
) -> None:
    # Closing a site under an active hold refuses new holds
    # but rewording, checking, and releasing stay open. A
    # deleted register row makes reads answer not-found while
    # releasing the orphan remains the repair path; released
    # orphan history then poisons listing until the site is
    # registered again (shared-core behaviour, pinned here).
    hold = _hold(hconn)
    sites.set_site_status(hconn, "NORTH", "closed")
    with pytest.raises(StateError, match="closed"):
        sitehold.place_hold(hconn, "NORTH", "Second finding")
    moved = sitehold.update_hold(hconn, hold["id"], severity="critical", actor="ops")
    assert moved["severity"] == "critical"
    assert sitehold.check_site_hold(hconn, "NORTH")["on_hold"] is True
    hconn.execute("DELETE FROM sites WHERE code = 'NORTH'")
    hconn.commit()
    with pytest.raises(NotFoundError, match="site"):
        sitehold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="site"):
        sitehold.check_site_hold(hconn, "NORTH")
    released = sitehold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    with pytest.raises(NotFoundError, match="site"):
        sitehold.list_holds(hconn)
    sites.create_site(hconn, code="NORTH", name="North cold store")
    assert [row["id"] for row in sitehold.list_holds(hconn)] == [hold["id"]]


def test_huge_and_bool_ids_are_validation_errors(
    hconn: sqlite3.Connection,
) -> None:
    # Ids past sqlite's integer range must not crash binding.
    for bad in (10**30, True, 1.5, "1"):
        with pytest.raises(ValidationError, match="site hold id"):
            sitehold.get_hold(hconn, bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError, match="site hold id"):
            sitehold.release_hold(hconn, bad)  # type: ignore[arg-type]
