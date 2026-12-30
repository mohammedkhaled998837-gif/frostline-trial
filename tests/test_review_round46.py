"""Adversarial review of the container hold register (round 46)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cli_helpers import run_captured, run_json
from frostline import containerhold, holds_service, yard
from frostline import db as db_module
from frostline.containerhold_schema import apply_containerhold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_containerhold_schema(conn)
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    yard.create_vehicle(
        conn,
        plate="RFR-77",
        kind="reefer_container",
        reefer_setpoint_milli=-18000,
    )
    yard.create_vehicle(conn, plate="TRL-204")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Door seal torn",
    **kwargs: object,
) -> dict:
    return containerhold.place_hold(
        conn,
        "MSKU-204",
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
        ("container_plate", b"MSKU-204"),
        ("category", b"safety"),
        ("severity", 3),
        ("reason", b"Door seal"),
        ("note", b"box sealed"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE container_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            containerhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            containerhold.refuse_if_container_held(hconn, "MSKU-204")
        hconn.execute(
            f"UPDATE container_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "container_plate": "MSKU-204",
                    "category": "safety",
                    "severity": "major",
                    "reason": "Door seal torn",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert containerhold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_plate_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # plate never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the handling guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" MSKU-204 ", "\tMSKU-204", "MSKU\u200b-204", "msku-204"):
        hconn.execute(
            "UPDATE container_holds SET container_plate = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            containerhold.check_container_hold(hconn, "MSKU-204")
        with pytest.raises(DatabaseError, match="incoherent"):
            containerhold.refuse_if_container_held(hconn, "MSKU-204")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Floor boards stained")
    hconn.execute(
        "UPDATE container_holds SET container_plate = 'MSKU-204' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert containerhold.check_container_hold(hconn, "MSKU-204")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_container_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO container_holds (container_plate, category, severity, "
        "reason, note, review_by, status, created_at, created_by, "
        "updated_at, updated_by, released_at, released_by, release_note) "
        "SELECT container_plate, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM container_holds "
        "WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        containerhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        containerhold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        containerhold.check_container_hold(hconn, "MSKU-204")
    with pytest.raises(DatabaseError, match="already has active hold"):
        containerhold.refuse_if_container_held(hconn, "MSKU-204")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = containerhold.release_hold(hconn, second_id, actor="ops")
    assert released["status"] == "released"
    assert containerhold.check_container_hold(hconn, "MSKU-204")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE container_holds SET container_plate = 'WOOD-9' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The handling guard does not consult the register, so the
    # orphan still fences its box; reads that name the container
    # refuse it as unknown, and releasing stays open as the
    # repair path.
    with pytest.raises(StateError, match="under a major safety cargo hold"):
        containerhold.refuse_if_container_held(hconn, "WOOD-9")
    with pytest.raises(NotFoundError, match="container"):
        containerhold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="container"):
        containerhold.check_container_hold(hconn, "WOOD-9")
    with pytest.raises(NotFoundError, match="container"):
        containerhold.list_holds(hconn, container_plate="RFR-77")
    released = containerhold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    containerhold.refuse_if_container_held(hconn, "WOOD-9")
    # The released orphan is history now, but list still judges
    # every grouped plate against the register, so it keeps
    # refusing until the container exists; per-container doors
    # for real containers are unaffected. Same shape as the
    # shared hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="container"):
        containerhold.list_holds(hconn, container_plate="RFR-77")
    assert containerhold.check_container_hold(hconn, "RFR-77")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    containerhold.release_hold(hconn, hold["id"], actor="ops")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut. A
    # bad reason on a trailer plate is likewise a validation
    # error, not the not-a-container refusal.
    with pytest.raises(ValidationError, match="container hold severity"):
        containerhold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        containerhold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        containerhold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        containerhold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    with pytest.raises(ValidationError, match="container hold reason"):
        containerhold.place_hold(hconn, "TRL-204", "Bad\u200breason")
    active = _hold(hconn, "Floor boards stained")
    with pytest.raises(ValidationError, match="actor"):
        containerhold.update_hold(
            hconn, active["id"], reason="Floor boards stained", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="container hold reason"):
        containerhold.place_hold(hconn, "RFR-77", "Bad\u200breason")
    with pytest.raises(ValidationError, match="container hold reason"):
        containerhold.place_hold(hconn, "RFR-77", "Setpoint \u212a")
    arabic = containerhold.place_hold(hconn, "RFR-77", "الحاوية تحتاج فحص")
    assert arabic["reason"] == "الحاوية تحتاج فحص"


def test_retired_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    # Retiring the container neither releases nor hides its
    # hold: the fence is history-keeping until released, and
    # only a new hold is refused once the box is retired.
    yard.set_vehicle_status(hconn, "MSKU-204", status="retired")
    assert containerhold.get_hold(hconn, hold["id"])["status"] == "active"
    assert containerhold.check_container_hold(hconn, "MSKU-204")["on_hold"] is True
    with pytest.raises(StateError, match="under a major safety cargo hold"):
        containerhold.refuse_if_container_held(hconn, "MSKU-204")
    moved = containerhold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = containerhold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    assert containerhold.check_container_hold(hconn, "MSKU-204")["on_hold"] is False
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, "Floor boards stained")
    # A hand-restored register row is not adopted: a lowercase
    # plate matched only through COLLATE NOCASE, a case-fold
    # twin beside the real row, and an unknown status all fail
    # closed as incoherent, while the handling guard still
    # fences on the hold itself.
    containerhold.place_hold(hconn, "RFR-77", "Temperature excursion review", actor="ops")
    hconn.execute("UPDATE yard_vehicles SET plate = 'rfr-77' WHERE plate = 'RFR-77'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        containerhold.check_container_hold(hconn, "RFR-77")
    with pytest.raises(StateError, match="under a major safety cargo hold"):
        containerhold.refuse_if_container_held(hconn, "RFR-77")
    hconn.execute(
        "INSERT INTO yard_vehicles (plate, kind, carrier_id, "
        "reefer_setpoint_milli, tolerance_milli, status, note, "
        "created_at, retired_at) "
        "SELECT 'RFR-77', kind, carrier_id, reefer_setpoint_milli, "
        "tolerance_milli, status, note, created_at, retired_at "
        "FROM yard_vehicles WHERE plate = 'rfr-77'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="duplicate identity"):
        containerhold.check_container_hold(hconn, "RFR-77")
    hconn.execute("DELETE FROM yard_vehicles WHERE plate = 'rfr-77'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE yard_vehicles SET status = 'vanished' WHERE plate = 'RFR-77'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        containerhold.check_container_hold(hconn, "RFR-77")
    # Register incoherence is never masked by the kind refusal:
    # a trailer row that is itself corrupt reads as incoherent,
    # not as a clean not-a-container refusal, and a blob kind
    # fails closed the same way.
    hconn.execute("UPDATE yard_vehicles SET status = 'vanished' WHERE plate = 'TRL-204'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        containerhold.place_hold(hconn, "TRL-204", "Door seal torn")
    hconn.execute(
        "UPDATE yard_vehicles SET status = 'active', plate = 'trl-204' WHERE plate = 'TRL-204'"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        containerhold.place_hold(hconn, "TRL-204", "Door seal torn")
    hconn.execute(
        "UPDATE yard_vehicles SET plate = 'TRL-204', kind = ? WHERE plate = 'trl-204'",
        (b"trailer",),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown kind"):
        containerhold.place_hold(hconn, "TRL-204", "Door seal torn")


def test_kind_flip_refuses_reads_but_guard_and_release_hold(
    hconn: sqlite3.Connection,
) -> None:
    # A box re-registered as a trailer while fenced is no longer
    # a container this register answers for: reads, check, and
    # rewording refuse it as not a container, while the handling
    # guard still fences on the hold itself and releasing stays
    # open as the repair path.
    hold = _hold(hconn)
    hconn.execute("UPDATE yard_vehicles SET kind = 'trailer' WHERE plate = 'MSKU-204'")
    hconn.commit()
    with pytest.raises(StateError, match="not a container"):
        containerhold.get_hold(hconn, hold["id"])
    with pytest.raises(StateError, match="not a container"):
        containerhold.check_container_hold(hconn, "MSKU-204")
    with pytest.raises(StateError, match="not a container"):
        containerhold.list_holds(hconn)
    with pytest.raises(StateError, match="not a container"):
        containerhold.update_hold(hconn, hold["id"], severity="minor")
    with pytest.raises(StateError, match="under a major safety cargo hold"):
        containerhold.refuse_if_container_held(hconn, "MSKU-204")
    released = containerhold.release_hold(hconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    containerhold.refuse_if_container_held(hconn, "MSKU-204")


def test_place_judges_register_inside_write_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The container judgement reads the yard register's kind as
    # well as its status, so it lives in this module rather than
    # wholly in the shared core. That judgement must still be
    # atomic with the insert: a box re-registered as a trailer
    # between the register check and the write would otherwise
    # take a cargo hold the kind rule refuses. The spy flips the
    # kind from a second connection at the exact handoff to the
    # core; either that write is locked out, or placing must
    # refuse.
    path = str(tmp_path / "race.db")
    conn = db_module.connect(path)
    other = db_module.connect(path)
    other.execute("PRAGMA busy_timeout = 0")
    try:
        apply_containerhold_schema(conn)
        yard.create_vehicle(conn, plate="MSKU-204", kind="container")
        real_place = holds_service.place_hold
        outcome: dict[str, bool] = {}

        def flip_then_place(*args: Any, **kwargs: Any) -> dict[str, Any]:
            try:
                other.execute("UPDATE yard_vehicles SET kind = 'trailer' WHERE plate = 'MSKU-204'")
                other.commit()
                outcome["flipped"] = True
            except sqlite3.OperationalError:
                outcome["flipped"] = False
            return real_place(*args, **kwargs)

        monkeypatch.setattr(holds_service, "place_hold", flip_then_place)
        try:
            created = containerhold.place_hold(conn, "MSKU-204", "Door seal torn")
        except StateError:
            created = None
        assert not outcome["flipped"] or created is None
        if created is not None:
            kind = conn.execute(
                "SELECT kind FROM yard_vehicles WHERE plate = 'MSKU-204'"
            ).fetchone()["kind"]
            assert kind == "container"
    finally:
        conn.close()
        other.close()


def test_container_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_containerhold_schema(conn)
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    yard.create_vehicle(
        conn,
        plate="RFR-77",
        kind="reefer_container",
        reefer_setpoint_milli=-18000,
    )
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "container-holds",
        "place",
        "MSKU-204",
        "Door seal torn",
        "--category",
        "safety",
        "--severity",
        "major",
        "--note",
        "Box sealed in yard",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "container-holds",
        "place",
        "RFR-77",
        "Excursion review",
        "--category",
        "inspection",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "container-holds", "list", "--container", "msku-204")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "container-holds",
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
    code, _out, err = run_captured(db_path, capsys, "container-holds", "show", str(10**30))
    assert code == 2
    assert "container hold id" in err
