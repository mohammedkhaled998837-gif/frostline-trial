"""Adversarial review of the pallet hold register (round 45)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import pallethold, pallets
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.pallethold_schema import apply_pallethold_schema
from frostline.pallets_schema import apply_pallets_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_pallets_schema(conn)
    apply_pallethold_schema(conn)
    pallets.create_pallet_type(conn, code="EUR-1", name="EUR exchange pallet", deposit_cents=1250)
    pallets.create_pallet_type(conn, code="PLASTIC-1", name="Plastic pool", deposit_cents=3000)
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Deck boards cracked",
    **kwargs: object,
) -> dict:
    return pallethold.place_hold(
        conn,
        "EUR-1",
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
        ("pallet_code", b"EUR-1"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Deck boards"),
        ("note", b"pool roped off"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE pallet_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            pallethold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            pallethold.refuse_if_pallet_held(hconn, "EUR-1")
        hconn.execute(
            f"UPDATE pallet_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "pallet_code": "EUR-1",
                    "category": "safety",
                    "severity": "major",
                    "reason": "Deck boards cracked",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert pallethold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # code never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the issue guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" EUR-1 ", "\tEUR-1", "EUR\u200b-1", "eur-1"):
        hconn.execute(
            "UPDATE pallet_holds SET pallet_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            pallethold.check_pallet_hold(hconn, "EUR-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            pallethold.refuse_if_pallet_held(hconn, "EUR-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Nails proud of deck")
    hconn.execute(
        "UPDATE pallet_holds SET pallet_code = 'EUR-1' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert pallethold.check_pallet_hold(hconn, "EUR-1")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_pallet_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO pallet_holds (pallet_code, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT pallet_code, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM pallet_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        pallethold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        pallethold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        pallethold.check_pallet_hold(hconn, "EUR-1")
    with pytest.raises(DatabaseError, match="already has active hold"):
        pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = pallethold.release_hold(hconn, second_id, actor="ops")
    assert released["status"] == "released"
    assert pallethold.check_pallet_hold(hconn, "EUR-1")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE pallet_holds SET pallet_code = 'WOOD-9' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The issue guard does not consult the register, so the
    # orphan still fences its pool; reads that name the type
    # refuse it as unknown, and releasing stays open as the
    # repair path.
    with pytest.raises(StateError, match="under a major safety pool hold"):
        pallethold.refuse_if_pallet_held(hconn, "WOOD-9")
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.check_pallet_hold(hconn, "WOOD-9")
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.list_holds(hconn, pallet_code="PLASTIC-1")
    released = pallethold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    pallethold.refuse_if_pallet_held(hconn, "WOOD-9")
    # The released orphan is history now, but list still judges
    # every grouped type against the register, so it keeps
    # refusing until the type exists; per-type doors for real
    # types are unaffected. Same shape as the shared
    # hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="pallet type"):
        pallethold.list_holds(hconn, pallet_code="PLASTIC-1")
    assert pallethold.check_pallet_hold(hconn, "PLASTIC-1")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    pallethold.release_hold(hconn, hold["id"], actor="ops")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="pallet hold severity"):
        pallethold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        pallethold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        pallethold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        pallethold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Nails proud of deck")
    with pytest.raises(ValidationError, match="actor"):
        pallethold.update_hold(
            hconn, active["id"], reason="Nails proud of deck", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="pallet hold reason"):
        pallethold.place_hold(hconn, "PLASTIC-1", "Bad\u200breason")
    with pytest.raises(ValidationError, match="pallet hold reason"):
        pallethold.place_hold(hconn, "PLASTIC-1", "Deck \u212a")
    arabic = pallethold.place_hold(hconn, "PLASTIC-1", "الباليتات تحتاج فحص")
    assert arabic["reason"] == "الباليتات تحتاج فحص"


def test_retired_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    # Retiring the type neither releases nor hides its hold:
    # the fence is history-keeping until released, and only a
    # new hold is refused once the type is retired.
    pallets.retire_pallet_type(hconn, "EUR-1", actor="ops")
    assert pallethold.get_hold(hconn, hold["id"])["status"] == "active"
    assert pallethold.check_pallet_hold(hconn, "EUR-1")["on_hold"] is True
    with pytest.raises(StateError, match="under a major safety pool hold"):
        pallethold.refuse_if_pallet_held(hconn, "EUR-1")
    moved = pallethold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = pallethold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assert pallethold.check_pallet_hold(hconn, "EUR-1")["on_hold"] is False
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, "Nails proud of deck")
    # A hand-restored register row is not adopted: a lowercase
    # code matched only through COLLATE NOCASE, a case-fold
    # twin beside the real row, and an unknown status all fail
    # closed as incoherent, while the issue guard still fences
    # on the hold itself.
    pallethold.place_hold(hconn, "PLASTIC-1", "Hygiene inspection due", actor="ops")
    hconn.execute("UPDATE pallet_types SET code = 'plastic-1' WHERE code = 'PLASTIC-1'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        pallethold.check_pallet_hold(hconn, "PLASTIC-1")
    with pytest.raises(StateError, match="under a major safety pool hold"):
        pallethold.refuse_if_pallet_held(hconn, "PLASTIC-1")
    hconn.execute(
        "INSERT INTO pallet_types (code, name, deposit_cents, exchangeable, "
        "status, note, created_at, retired_at) "
        "SELECT 'PLASTIC-1', name, deposit_cents, exchangeable, status, note, "
        "created_at, retired_at FROM pallet_types WHERE code = 'plastic-1'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="duplicate identity"):
        pallethold.check_pallet_hold(hconn, "PLASTIC-1")
    hconn.execute("DELETE FROM pallet_types WHERE code = 'plastic-1'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE pallet_types SET status = 'vanished' WHERE code = 'PLASTIC-1'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        pallethold.check_pallet_hold(hconn, "PLASTIC-1")


def test_pallet_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_pallets_schema(conn)
    apply_pallethold_schema(conn)
    pallets.create_pallet_type(conn, code="EUR-1", name="EUR exchange pallet", deposit_cents=1250)
    pallets.create_pallet_type(conn, code="PLASTIC-1", name="Plastic pool", deposit_cents=3000)
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "EUR-1",
        "Deck boards cracked",
        "--category",
        "safety",
        "--severity",
        "major",
        "--note",
        "Pool roped off",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "PLASTIC-1",
        "Hygiene inspection due",
        "--category",
        "inspection",
        "--severity",
        "minor",
    )
    listed = run_json(db_path, capsys, "pallet-holds", "list", "--pallet", "eur-1")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "pallet-holds",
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
    code, _out, err = run_captured(db_path, capsys, "pallet-holds", "show", str(10**30))
    assert code == 2
    assert "pallet hold id" in err
