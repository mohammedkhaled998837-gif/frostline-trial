"""Adversarial review of the location hold register (round 42)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import locationhold, locations
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.locationhold_schema import apply_locationhold_schema
from helpers import seed_chamber


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_locationhold_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Rack upright bent",
    **kwargs: object,
) -> dict:
    return locationhold.place_hold(
        conn,
        "A-01-2",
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
        ("location_code", b"A-01-2"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Rack upright"),
        ("note", b"bay taped off"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE location_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            locationhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            locationhold.refuse_if_location_held(hconn, "A-01-2")
        hconn.execute(
            f"UPDATE location_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "location_code": "A-01-2",
                    "category": "safety",
                    "severity": "major",
                    "reason": "Rack upright bent",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert locationhold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # code never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the movement guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" A-01-2 ", "\tA-01-2", "A\u200b-01-2", "a-01-2"):
        hconn.execute(
            "UPDATE location_holds SET location_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            locationhold.check_location_hold(hconn, "A-01-2")
        with pytest.raises(DatabaseError, match="incoherent"):
            locationhold.refuse_if_location_held(hconn, "A-01-2")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Sprinkler leaking")
    hconn.execute(
        "UPDATE location_holds SET location_code = 'A-01-2' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert locationhold.check_location_hold(hconn, "A-01-2")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_location_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO location_holds (location_code, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT location_code, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM location_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        locationhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        locationhold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        locationhold.check_location_hold(hconn, "A-01-2")
    with pytest.raises(DatabaseError, match="already has active hold"):
        locationhold.refuse_if_location_held(hconn, "A-01-2")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = locationhold.release_hold(hconn, second_id, actor="ops")
    assert released["status"] == "released"
    assert locationhold.check_location_hold(hconn, "A-01-2")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE location_holds SET location_code = 'Z-99-9' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The movement guard does not consult the register, so the
    # orphan still fences its location; reads that name the
    # location refuse it as unknown, and releasing stays open
    # as the repair path.
    with pytest.raises(StateError, match="under a major safety access hold"):
        locationhold.refuse_if_location_held(hconn, "Z-99-9")
    with pytest.raises(NotFoundError, match="location"):
        locationhold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="location"):
        locationhold.check_location_hold(hconn, "Z-99-9")
    with pytest.raises(NotFoundError, match="location"):
        locationhold.list_holds(hconn, location_code="A-01-3")
    released = locationhold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    locationhold.refuse_if_location_held(hconn, "Z-99-9")
    # The released orphan is history now, but list still judges
    # every grouped location against the register, so it keeps
    # refusing until the location exists; per-location doors
    # for real locations are unaffected. Same shape as the
    # shared hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="location"):
        locationhold.list_holds(hconn, location_code="A-01-3")
    assert locationhold.check_location_hold(hconn, "A-01-3")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    locationhold.release_hold(hconn, hold["id"], actor="ops")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="location hold severity"):
        locationhold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        locationhold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        locationhold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        locationhold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Sprinkler leaking")
    with pytest.raises(ValidationError, match="actor"):
        locationhold.update_hold(
            hconn, active["id"], reason="Sprinkler leaking", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="location hold reason"):
        locationhold.place_hold(hconn, "A-01-3", "Bad\u200breason")
    with pytest.raises(ValidationError, match="location hold reason"):
        locationhold.place_hold(hconn, "A-01-3", "Rack \u212a")
    arabic = locationhold.place_hold(hconn, "A-01-3", "الرف تالف ويحتاج إصلاح")
    assert arabic["reason"] == "الرف تالف ويحتاج إصلاح"


def test_decommissioned_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    locations.update_location(hconn, "A-01-2", status="decommissioned")
    # A decommissioned location takes no new hold, but its
    # existing hold is history: readable, rewordable,
    # checkable, releasable.
    with pytest.raises(StateError, match="decommissioned"):
        _hold(hconn, "Sprinkler leaking")
    assert locationhold.get_hold(hconn, hold["id"])["status"] == "active"
    assert locationhold.check_location_hold(hconn, "A-01-2")["on_hold"] is True
    moved = locationhold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = locationhold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assert locationhold.check_location_hold(hconn, "A-01-2")["on_hold"] is False
    # A hand-restored register row is not adopted: a lowercase
    # code matched only through COLLATE NOCASE and an unknown
    # status both fail closed as incoherent, while the movement
    # guard still fences on the hold itself.
    locationhold.place_hold(hconn, "A-01-3", "Sprinkler leaking", actor="ops")
    hconn.execute("UPDATE locations SET code = 'a-01-3' WHERE code = 'A-01-3'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        locationhold.check_location_hold(hconn, "A-01-3")
    with pytest.raises(StateError, match="under a major safety access hold"):
        locationhold.refuse_if_location_held(hconn, "A-01-3")
    hconn.execute("UPDATE locations SET code = 'A-01-3' WHERE code = 'a-01-3'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE locations SET status = 'vanished' WHERE code = 'A-01-3'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        locationhold.check_location_hold(hconn, "A-01-3")


def test_location_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_locationhold_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "location-holds",
        "place",
        "A-01-2",
        "Rack upright bent",
        "--category",
        "safety",
        "--severity",
        "major",
        "--note",
        "Bay taped off",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "location-holds",
        "place",
        "A-01-3",
        "Sprinkler leaking",
        "--category",
        "maintenance",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "location-holds", "list", "--location", "a-01-2")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "location-holds",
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
    code, _out, err = run_captured(db_path, capsys, "location-holds", "show", str(10**30))
    assert code == 2
    assert "location hold id" in err
