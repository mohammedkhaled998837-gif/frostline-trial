"""Adversarial review of the asset hold register (round 43)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import assethold, assets
from frostline import db as db_module
from frostline.assethold_schema import apply_assethold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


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
    reason: str = "Mast chain cracked",
    **kwargs: object,
) -> dict:
    return assethold.place_hold(
        conn,
        "FORK-1",
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_nontext_stored_fields_fail_closed_as_incoherent(
    hconn: sqlite3.Connection,
) -> None:
    # Blob or integer stored fields must read as an incoherent
    # row, never as caller-style validation or, worse, as a
    # clean empty value. Category and severity shapes are staged
    # with checks ignored, the way a hand-restored file could
    # carry them; review_by 0 and an empty blob are the falsy
    # shapes an ``or None`` shortcut would wave through.
    hold = _hold(hconn, review_by="2027-01-15")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    for column, value in (
        ("asset_code", b"FORK-1"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Mast chain"),
        ("note", b"keys locked away"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE asset_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            assethold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            assethold.refuse_if_asset_held(hconn, "FORK-1")
        hconn.execute(
            f"UPDATE asset_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "asset_code": "FORK-1",
                    "category": "safety",
                    "severity": "major",
                    "reason": "Mast chain cracked",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert assethold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # code never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the operating guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" FORK-1 ", "\tFORK-1", "FORK\u200b-1", "fork-1"):
        hconn.execute(
            "UPDATE asset_holds SET asset_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            assethold.check_asset_hold(hconn, "FORK-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            assethold.refuse_if_asset_held(hconn, "FORK-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Hydraulic leak")
    hconn.execute(
        "UPDATE asset_holds SET asset_code = 'FORK-1' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert assethold.check_asset_hold(hconn, "FORK-1")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_asset_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO asset_holds (asset_code, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT asset_code, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM asset_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        assethold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        assethold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        assethold.check_asset_hold(hconn, "FORK-1")
    with pytest.raises(DatabaseError, match="already has active hold"):
        assethold.refuse_if_asset_held(hconn, "FORK-1")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = assethold.release_hold(hconn, second_id, actor="ops")
    assert released["status"] == "released"
    assert assethold.check_asset_hold(hconn, "FORK-1")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE asset_holds SET asset_code = 'VAN-9' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The operating guard does not consult the register, so the
    # orphan still fences its asset; reads that name the asset
    # refuse it as unknown, and releasing stays open as the
    # repair path.
    with pytest.raises(StateError, match="under a major safety service hold"):
        assethold.refuse_if_asset_held(hconn, "VAN-9")
    with pytest.raises(NotFoundError, match="asset"):
        assethold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="asset"):
        assethold.check_asset_hold(hconn, "VAN-9")
    with pytest.raises(NotFoundError, match="asset"):
        assethold.list_holds(hconn, asset_code="COMP-01")
    released = assethold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assethold.refuse_if_asset_held(hconn, "VAN-9")
    # The released orphan is history now, but list still judges
    # every grouped asset against the register, so it keeps
    # refusing until the asset exists; per-asset doors for real
    # assets are unaffected. Same shape as the shared
    # hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="asset"):
        assethold.list_holds(hconn, asset_code="COMP-01")
    assert assethold.check_asset_hold(hconn, "COMP-01")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    assethold.release_hold(hconn, hold["id"], actor="ops")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="asset hold severity"):
        assethold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        assethold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        assethold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        assethold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Hydraulic leak")
    with pytest.raises(ValidationError, match="actor"):
        assethold.update_hold(hconn, active["id"], reason="Hydraulic leak", actor="bad\u200bactor")
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="asset hold reason"):
        assethold.place_hold(hconn, "COMP-01", "Bad\u200breason")
    with pytest.raises(ValidationError, match="asset hold reason"):
        assethold.place_hold(hconn, "COMP-01", "Breaker \u212a")
    arabic = assethold.place_hold(hconn, "COMP-01", "الكمبريسور يحتاج صيانة")
    assert arabic["reason"] == "الكمبريسور يحتاج صيانة"


def test_disposed_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    # Disposing the asset neither releases nor hides its hold:
    # the fence is history-keeping until released, and only a
    # new hold is refused once the asset is disposed.
    assets.dispose_asset(hconn, "FORK-1", disposed_on="2026-12-01", kind="scrap")
    assert assethold.get_hold(hconn, hold["id"])["status"] == "active"
    assert assethold.check_asset_hold(hconn, "FORK-1")["on_hold"] is True
    with pytest.raises(StateError, match="under a major safety service hold"):
        assethold.refuse_if_asset_held(hconn, "FORK-1")
    moved = assethold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = assethold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assert assethold.check_asset_hold(hconn, "FORK-1")["on_hold"] is False
    with pytest.raises(StateError, match="disposed"):
        _hold(hconn, "Hydraulic leak")
    # A hand-restored register row is not adopted: a lowercase
    # code matched only through COLLATE NOCASE, a case-fold twin
    # beside the real row, and an unknown status all fail
    # closed as incoherent, while the operating guard still
    # fences on the hold itself.
    assethold.place_hold(hconn, "COMP-01", "Breaker tripping", actor="ops")
    hconn.execute("UPDATE fixed_assets SET code = 'comp-01' WHERE code = 'COMP-01'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        assethold.check_asset_hold(hconn, "COMP-01")
    with pytest.raises(StateError, match="under a major safety service hold"):
        assethold.refuse_if_asset_held(hconn, "COMP-01")
    hconn.execute(
        "INSERT INTO fixed_assets (code, name, category, acquired_on, "
        "cost_cents, salvage_cents, useful_life_months, created_at, "
        "updated_at) SELECT 'COMP-01', name, category, acquired_on, "
        "cost_cents, salvage_cents, useful_life_months, created_at, "
        "updated_at FROM fixed_assets WHERE code = 'comp-01'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="duplicate identity"):
        assethold.check_asset_hold(hconn, "COMP-01")
    hconn.execute("DELETE FROM fixed_assets WHERE code = 'comp-01'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE fixed_assets SET status = 'vanished' WHERE code = 'COMP-01'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        assethold.check_asset_hold(hconn, "COMP-01")


def test_asset_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_assethold_schema(conn)
    _asset(conn)
    _asset(conn, "COMP-01")
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "FORK-1",
        "Mast chain cracked",
        "--category",
        "safety",
        "--severity",
        "major",
        "--note",
        "Keys locked away",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "COMP-01",
        "Breaker tripping",
        "--category",
        "maintenance",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "asset-holds", "list", "--asset", "fork-1")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "asset-holds",
        "update",
        str(created["id"]),
        "--note",
        "",
        "--review-by",
        "",
    )
    assert cleared["changed"] == ["note", "review_by"]
    assert cleared["note"] == ""
    assert cleared["review_by"] == ""
    code, _out, err = run_captured(db_path, capsys, "asset-holds", "show", str(10**30))
    assert code == 2
    assert "asset hold id" in err
