"""Adversarial review of the sensor hold register (round 40)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from chambers_helpers import make_chamber, make_sensor
from cli_helpers import run_captured, run_json
from frostline import chambers, sensorhold
from frostline import db as db_module
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.sensorhold_schema import apply_sensorhold_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sensorhold_schema(conn)
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    make_sensor(conn, "FZ-01-S2")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Drifting 2 degrees high",
    **kwargs: object,
) -> dict:
    return sensorhold.place_hold(
        conn,
        "FZ-01-S1",
        reason,
        actor="quality",
        **kwargs,  # type: ignore[arg-type]
    )


def test_nontext_stored_fields_fail_closed_as_incoherent(
    hconn: sqlite3.Connection,
) -> None:
    # The door-hold reviewer round found stored blob/integer
    # fields escaping as caller-style ValidationError; the sensor
    # register was written with the conversion wrap, and this
    # pins that it stays incoherent at every door. Category and
    # severity shapes are staged with checks ignored, the way a
    # hand-restored file could carry them.
    hold = _hold(hconn, review_by="2027-01-15")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    for column, value in (
        ("sensor_code", b"FZ-01-S1"),
        ("category", b"drift"),
        ("severity", 3),
        ("reason", b"Drifting"),
        ("note", b"pair check"),
        ("review_by", 20270115),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE sensor_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            sensorhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
        hconn.execute(
            f"UPDATE sensor_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "sensor_code": "FZ-01-S1",
                    "category": "calibration",
                    "severity": "major",
                    "reason": "Drifting 2 degrees high",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert sensorhold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored code
    # never matches through COLLATE NOCASE, so matching first
    # would let the hold vanish from check, placing, and the
    # reading guard. Every stored row is judged first, so each
    # shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" FZ-01-S1 ", "\tFZ-01-S1", "FZ\u200b-01-S1", "fz-01-s1"):
        hconn.execute(
            "UPDATE sensor_holds SET sensor_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            sensorhold.check_sensor_hold(hconn, "FZ-01-S1")
        with pytest.raises(DatabaseError, match="incoherent"):
            sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Probe cable frayed")
    hconn.execute(
        "UPDATE sensor_holds SET sensor_code = 'FZ-01-S1' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_sensor_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO sensor_holds (sensor_code, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT sensor_code, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM sensor_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        sensorhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        sensorhold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        sensorhold.check_sensor_hold(hconn, "FZ-01-S1")
    with pytest.raises(DatabaseError, match="already has active hold"):
        sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S1")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = sensorhold.release_hold(hconn, second_id, actor="quality")
    assert released["status"] == "released"
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE sensor_holds SET sensor_code = 'FZ-01-S99' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The reading guard does not consult the register, so the
    # orphan still fences its sensor; reads that name the sensor
    # refuse it as unknown, and releasing stays open as repair.
    with pytest.raises(StateError, match="under a major calibration hold"):
        sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S99")
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.check_sensor_hold(hconn, "FZ-01-S99")
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.list_holds(hconn, sensor_code="FZ-01-S2")
    released = sensorhold.release_hold(hconn, hold["id"], actor="quality")
    assert released["status"] == "released"
    sensorhold.refuse_if_sensor_held(hconn, "FZ-01-S99")
    # The released orphan is history now, but list still judges
    # every grouped sensor against the register, so it keeps
    # refusing until the sensor exists; per-sensor doors for
    # real sensors are unaffected. Same shape as the shared
    # hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="sensor"):
        sensorhold.list_holds(hconn, sensor_code="FZ-01-S2")
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S2")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    sensorhold.release_hold(hconn, hold["id"], actor="quality")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="sensor hold severity"):
        sensorhold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        sensorhold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        sensorhold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        sensorhold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Probe cable frayed")
    with pytest.raises(ValidationError, match="actor"):
        sensorhold.update_hold(
            hconn, active["id"], reason="Probe cable frayed", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="sensor hold reason"):
        sensorhold.place_hold(hconn, "FZ-01-S2", "Bad\u200breason")
    with pytest.raises(ValidationError, match="sensor hold reason"):
        sensorhold.place_hold(hconn, "FZ-01-S2", "Drifting \u212a")
    arabic = sensorhold.place_hold(hconn, "FZ-01-S2", "الحساس بيقرأ أعلى من الحقيقي")
    assert arabic["reason"] == "الحساس بيقرأ أعلى من الحقيقي"


def test_retired_sensor_history_stays_open(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    chambers.set_sensor_status(hconn, "FZ-01-S1", status="retired")
    # A retired sensor takes no new hold, but its existing hold
    # is history: readable, rewordable, checkable, releasable.
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, "Probe cable frayed")
    assert sensorhold.get_hold(hconn, hold["id"])["status"] == "active"
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1")["on_hold"] is True
    moved = sensorhold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = sensorhold.release_hold(hconn, hold["id"], actor="quality")
    assert released["status"] == "released"
    assert sensorhold.check_sensor_hold(hconn, "FZ-01-S1")["on_hold"] is False


def test_sensor_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_sensorhold_schema(conn)
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    make_sensor(conn, "FZ-01-S2")
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S1",
        "Drifting 2 degrees high",
        "--category",
        "calibration",
        "--severity",
        "major",
        "--note",
        "Pair check",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S2",
        "Link down",
        "--category",
        "communication",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "sensor-holds", "list", "--sensor", "fz-01-s1")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "sensor-holds",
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
    code, _out, err = run_captured(db_path, capsys, "sensor-holds", "show", str(10**30))
    assert code == 2
    assert "sensor hold id" in err
