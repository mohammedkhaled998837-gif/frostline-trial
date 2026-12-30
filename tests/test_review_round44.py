"""Adversarial review of the vehicle hold register (round 44)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import holds_service, vehiclehold, yard
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.vehiclehold_schema import apply_vehiclehold_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_vehiclehold_schema(conn)
    yard.create_vehicle(conn, plate="TRL-204")
    yard.create_vehicle(conn, plate="CNT-77", kind="container")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Landing leg cracked",
    **kwargs: object,
) -> dict:
    return vehiclehold.place_hold(
        conn,
        "TRL-204",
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
        ("vehicle_plate", b"TRL-204"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Landing leg"),
        ("note", b"keys locked away"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE vehicle_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            vehiclehold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
        hconn.execute(
            f"UPDATE vehicle_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "vehicle_plate": "TRL-204",
                    "category": "safety",
                    "severity": "major",
                    "reason": "Landing leg cracked",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert vehiclehold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_plate_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # plate never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the dispatch guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" TRL-204 ", "\tTRL-204", "TRL\u200b-204", "trl-204"):
        hconn.execute(
            "UPDATE vehicle_holds SET vehicle_plate = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            vehiclehold.check_vehicle_hold(hconn, "TRL-204")
        with pytest.raises(DatabaseError, match="incoherent"):
            vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Brake line leaking")
    hconn.execute(
        "UPDATE vehicle_holds SET vehicle_plate = 'TRL-204' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_vehicle_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO vehicle_holds (vehicle_plate, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT vehicle_plate, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM vehicle_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        vehiclehold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        vehiclehold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        vehiclehold.check_vehicle_hold(hconn, "TRL-204")
    with pytest.raises(DatabaseError, match="already has active hold"):
        vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = vehiclehold.release_hold(hconn, second_id, actor="ops")
    assert released["status"] == "released"
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE vehicle_holds SET vehicle_plate = 'TRL-999' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The dispatch guard does not consult the register, so the
    # orphan still fences its vehicle; reads that name the
    # vehicle refuse it as unknown, and releasing stays open as
    # the repair path.
    with pytest.raises(StateError, match="under a major safety roadworthiness hold"):
        vehiclehold.refuse_if_vehicle_held(hconn, "TRL-999")
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.check_vehicle_hold(hconn, "TRL-999")
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.list_holds(hconn, vehicle_plate="CNT-77")
    released = vehiclehold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    vehiclehold.refuse_if_vehicle_held(hconn, "TRL-999")
    # The released orphan is history now, but list still judges
    # every grouped vehicle against the register, so it keeps
    # refusing until the vehicle exists; per-vehicle doors for
    # real vehicles are unaffected. Same shape as the shared
    # hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="vehicle"):
        vehiclehold.list_holds(hconn, vehicle_plate="CNT-77")
    assert vehiclehold.check_vehicle_hold(hconn, "CNT-77")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    vehiclehold.release_hold(hconn, hold["id"], actor="ops")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="vehicle hold severity"):
        vehiclehold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        vehiclehold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        vehiclehold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        vehiclehold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Brake line leaking")
    with pytest.raises(ValidationError, match="actor"):
        vehiclehold.update_hold(
            hconn, active["id"], reason="Brake line leaking", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="vehicle hold reason"):
        vehiclehold.place_hold(hconn, "CNT-77", "Bad\u200breason")
    with pytest.raises(ValidationError, match="vehicle hold reason"):
        vehiclehold.place_hold(hconn, "CNT-77", "Brake \u212a")
    arabic = vehiclehold.place_hold(hconn, "CNT-77", "الفرامل تحتاج صيانة")
    assert arabic["reason"] == "الفرامل تحتاج صيانة"


def test_retired_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    # Retiring the vehicle neither releases nor hides its hold:
    # the fence is history-keeping until released, and only a
    # new hold is refused once the vehicle is retired.
    yard.set_vehicle_status(hconn, "TRL-204", status="retired", actor="ops")
    assert vehiclehold.get_hold(hconn, hold["id"])["status"] == "active"
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204")["on_hold"] is True
    with pytest.raises(StateError, match="under a major safety roadworthiness hold"):
        vehiclehold.refuse_if_vehicle_held(hconn, "TRL-204")
    moved = vehiclehold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = vehiclehold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assert vehiclehold.check_vehicle_hold(hconn, "TRL-204")["on_hold"] is False
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, "Brake line leaking")
    # A hand-restored register row is not adopted: a lowercase
    # plate matched only through COLLATE NOCASE, a case-fold
    # twin beside the real row, and an unknown status all fail
    # closed as incoherent, while the dispatch guard still
    # fences on the hold itself.
    vehiclehold.place_hold(hconn, "CNT-77", "Door seal torn", actor="ops")
    hconn.execute("UPDATE yard_vehicles SET plate = 'cnt-77' WHERE plate = 'CNT-77'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        vehiclehold.check_vehicle_hold(hconn, "CNT-77")
    with pytest.raises(StateError, match="under a major safety roadworthiness hold"):
        vehiclehold.refuse_if_vehicle_held(hconn, "CNT-77")
    hconn.execute(
        "INSERT INTO yard_vehicles (plate, kind, carrier_id, "
        "reefer_setpoint_milli, tolerance_milli, status, note, created_at, "
        "retired_at) SELECT 'CNT-77', kind, carrier_id, "
        "reefer_setpoint_milli, tolerance_milli, status, note, created_at, "
        "retired_at FROM yard_vehicles WHERE plate = 'cnt-77'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="duplicate identity"):
        vehiclehold.check_vehicle_hold(hconn, "CNT-77")
    hconn.execute("DELETE FROM yard_vehicles WHERE plate = 'cnt-77'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE yard_vehicles SET status = 'vanished' WHERE plate = 'CNT-77'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        vehiclehold.check_vehicle_hold(hconn, "CNT-77")


def test_place_judges_register_inside_write_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The yard register is keyed by plate, so vehicle holds judge
    # it in this module rather than in the shared core. That
    # judgement must still be atomic with the insert: a vehicle
    # retired between the register check and the write would
    # otherwise take a new hold the retired rule refuses. The
    # spy retires the vehicle from a second connection at the
    # exact handoff to the core; either that write is locked
    # out, or placing must refuse. The bound place operation
    # captures the core at import, so the spy sits on
    # place_head, the handoff the core itself makes.
    path = str(tmp_path / "race.db")
    conn = db_module.connect(path)
    other = db_module.connect(path)
    other.execute("PRAGMA busy_timeout = 0")
    try:
        apply_vehiclehold_schema(conn)
        yard.create_vehicle(conn, plate="TRL-204")
        real_place = holds_service.place_head
        outcome: dict[str, bool] = {}

        def retire_then_place(*args: Any, **kwargs: Any) -> dict[str, Any]:
            try:
                other.execute(
                    "UPDATE yard_vehicles SET status = 'retired', "
                    "retired_at = '2026-12-27T00:00:00Z' WHERE plate = 'TRL-204'"
                )
                other.commit()
                outcome["retired"] = True
            except sqlite3.OperationalError:
                outcome["retired"] = False
            return real_place(*args, **kwargs)

        monkeypatch.setattr(holds_service, "place_head", retire_then_place)
        try:
            created = vehiclehold.place_hold(conn, "TRL-204", "Landing leg cracked")
        except StateError:
            created = None
        assert not outcome["retired"] or created is None
        if created is not None:
            status = conn.execute(
                "SELECT status FROM yard_vehicles WHERE plate = 'TRL-204'"
            ).fetchone()["status"]
            assert status == "active"
    finally:
        conn.close()
        other.close()


def test_vehicle_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_vehiclehold_schema(conn)
    yard.create_vehicle(conn, plate="TRL-204")
    yard.create_vehicle(conn, plate="CNT-77", kind="container")
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "vehicle-holds",
        "place",
        "TRL-204",
        "Landing leg cracked",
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
        "vehicle-holds",
        "place",
        "CNT-77",
        "Door seal torn",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "vehicle-holds", "list", "--vehicle", "trl-204")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "vehicle-holds",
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
    code, _out, err = run_captured(db_path, capsys, "vehicle-holds", "show", str(10**30))
    assert code == 2
    assert "vehicle hold id" in err
