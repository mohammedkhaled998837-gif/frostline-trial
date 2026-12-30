"""Service tests for the asset hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import assethold, assets
from frostline.assethold_schema import apply_assethold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


def _asset(conn: sqlite3.Connection, code: str = "FORK-1") -> None:
    assets.register_asset(
        conn,
        code=code,
        name="Reach forklift",
        category="handling",
        acquired_on="2024-01-15",
        cost_cents=900000,
        salvage_cents=90000,
        useful_life_months=60,
    )


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_assethold_schema(conn)
    _asset(conn)
    _asset(conn, "COMP-01")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    asset: str = "FORK-1",
    reason: str = "Mast  chain cracked",
    **kwargs: object,
) -> dict:
    return assethold.place_hold(
        conn,
        asset,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS asset_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="asset hold table is missing"):
        assethold.place_hold(conn, "FORK-1", "Mast chain cracked")
    # The operating-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    assethold.refuse_if_asset_held(conn, "FORK-1")
    with pytest.raises(ValidationError, match="asset code"):
        assethold.refuse_if_asset_held(conn, "FOR\u212a-1")
    apply_assethold_schema(conn)
    apply_assethold_schema(conn)  # second apply is a no-op
    _asset(conn)
    created = assethold.place_hold(conn, "fork-1", "Mast chain cracked")
    assert created["asset_code"] == "FORK-1"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="damage",
        severity="critical",
        note="Keys  locked away",
        review_by="2027-01-15",
    )
    assert created["asset_code"] == "FORK-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["reason"] == "Mast chain cracked"
    assert created["note"] == "Keys locked away"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'asset_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("asset_hold.placed", f"FORK-1/{created['id']}")
    ]


def test_one_active_hold_per_asset(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active service hold"):
        _hold(hconn, reason="Hydraulic leak")
    other = _hold(hconn, asset="COMP-01")
    assert other["asset_code"] == "COMP-01"
    assethold.release_hold(hconn, first["id"], actor="ops")
    replacement = _hold(hconn, reason="Hydraulic leak")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in assethold.list_holds(hconn, asset_code="fork-1")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert assethold.check_asset_hold(hconn, "FORK-1") == {
        "asset_code": "FORK-1",
        "on_hold": False,
        "hold": None,
    }
    assethold.refuse_if_asset_held(hconn, "FORK-1")
    created = _hold(hconn, category="damage", severity="critical")
    checked = assethold.check_asset_hold(hconn, "fork-1")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical damage service hold"):
        assethold.refuse_if_asset_held(hconn, "FORK-1")
    assethold.release_hold(hconn, created["id"])
    assert assethold.check_asset_hold(hconn, "FORK-1")["on_hold"] is False
    assethold.refuse_if_asset_held(hconn, "FORK-1")
    with pytest.raises(NotFoundError, match="asset"):
        assethold.check_asset_hold(hconn, "VAN-9")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Keys locked away", review_by="2027-01-15")
    unchanged = assethold.update_hold(hconn, created["id"], reason="Mast chain cracked")
    assert unchanged["changed"] == []
    moved = assethold.update_hold(
        hconn,
        created["id"],
        note="",
        category="inspection",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = assethold.release_hold(
        hconn, created["id"], note="Chain  replaced and load-tested", actor="ops"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Chain replaced and load-tested"
    assert released["released_by"] == "ops"
    again = assethold.release_hold(hconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        assethold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'asset_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "asset_hold.placed",
        "asset_hold.updated",
        "asset_hold.released",
    ]


def test_validation_and_asset_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="asset hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="asset hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="asset hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="asset hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="asset"):
        _hold(hconn, asset="VAN-9")
    # A disposed asset takes no new hold.
    assets.dispose_asset(hconn, "COMP-01", disposed_on="2026-12-01", kind="scrap")
    with pytest.raises(StateError, match="disposed"):
        _hold(hconn, asset="COMP-01")
    with pytest.raises(ValidationError, match="asset hold id"):
        assethold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="asset hold"):
        assethold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="damage", severity="critical")
    _hold(hconn, asset="COMP-01", category="security", severity="minor")
    assethold.release_hold(hconn, first["id"])
    assert [hold["asset_code"] for hold in assethold.list_holds(hconn)] == [
        "COMP-01",
        "FORK-1",
    ]
    assert [hold["asset_code"] for hold in assethold.list_holds(hconn, status="active")] == [
        "COMP-01"
    ]
    assert [hold["asset_code"] for hold in assethold.list_holds(hconn, category="damage")] == [
        "FORK-1"
    ]
    assert [hold["asset_code"] for hold in assethold.list_holds(hconn, severity="minor")] == [
        "COMP-01"
    ]
    assert [hold["asset_code"] for hold in assethold.list_holds(hconn, asset_code="fork-1")] == [
        "FORK-1"
    ]
    with pytest.raises(ValidationError, match="asset hold status"):
        assethold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE asset_holds SET reason = 'Mast  chain cracked' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        assethold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        assethold.check_asset_hold(hconn, "FORK-1")
    with pytest.raises(DatabaseError, match="incoherent"):
        assethold.refuse_if_asset_held(hconn, "FORK-1")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE asset_holds SET reason = 'Mast chain cracked', asset_code = 'VAN-9' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="asset"):
        assethold.get_hold(hconn, created["id"])
    released = assethold.release_hold(hconn, created["id"], actor="ops")
    assert released["status"] == "released"
