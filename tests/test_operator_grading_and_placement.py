"""Excursion grading and chamber placement are operator choices.

No law or standard grades an excursion minor/major/critical at
2C/5C/4h, and no standard says which chamber kinds may hold a
temperature class. Frostline therefore grades only with thresholds
the operator stated for that chamber (an unconfigured chamber's
excursions are honestly ``ungraded``, never silently graded), and
places stock only into chamber kinds the operator stated for that
product (an unstated product is refused at putaway, naming the
choice, instead of being judged by a built-in table).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import catalog, chambers, chambers_monitoring, inventory, monitoring
from frostline.cli import main
from frostline.errors import StateError, ValidationError

T0 = "2026-12-20T00:00:00Z"


def _chamber(conn: sqlite3.Connection, code: str = "FZ-01", **grading: int) -> dict:
    return chambers.create_chamber(
        conn,
        code=code,
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
        actor="sam",
        **grading,
    )


def _breach(conn: sqlite3.Connection, temp_milli: int, at: str = T0) -> dict:
    result = chambers_monitoring.record_reading(
        conn, sensor_code="FZ-01-S1", temp_milli=temp_milli, recorded_at=at, actor="sam"
    )
    return chambers_monitoring.get_excursion(conn, result["excursion_id"])


def test_unconfigured_chamber_excursion_is_ungraded_not_invented(
    conn: sqlite3.Connection,
) -> None:
    created = _chamber(conn)
    assert created["severity_grading_configured"] is False
    assert created["severity_minor_limit_milli"] is None
    chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-S1", actor="sam")
    # 1C beyond the band: the old built-in table called this minor.
    excursion = _breach(conn, -17_000)
    assert excursion["severity"] == "ungraded"
    assert excursion["status"] == "open"
    report = chambers_monitoring.excursion_report(conn)
    assert report["by_severity"]["ungraded"] == 1
    listed = chambers_monitoring.list_excursions(conn, severity="ungraded")
    assert [row["id"] for row in listed] == [excursion["id"]]


def test_operator_thresholds_grade_instead_of_built_in_ones(
    conn: sqlite3.Connection,
) -> None:
    created = _chamber(
        conn,
        severity_minor_limit_milli=1_000,
        severity_major_limit_milli=3_000,
        severity_sustained_minutes=60,
    )
    assert created["severity_grading_configured"] is True
    chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-S1", actor="sam")
    # 1.5C beyond the band is major under the operator's 1C/3C limits,
    # where the old built-in 2C/5C table said minor.
    excursion = _breach(conn, -16_500)
    assert excursion["severity"] == "major"
    # Sustained past the operator's 60 minutes it escalates one grade,
    # not after a built-in four hours.
    chambers_monitoring.record_reading(
        conn,
        sensor_code="FZ-01-S1",
        temp_milli=-16_500,
        recorded_at="2026-12-20T01:30:00Z",
        actor="sam",
    )
    assert chambers_monitoring.get_excursion(conn, excursion["id"])["severity"] == "critical"


def test_partial_or_reversed_grading_thresholds_are_refused(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError, match="severity grading"):
        _chamber(conn, severity_minor_limit_milli=1_000)
    with pytest.raises(ValidationError, match="severity grading"):
        _chamber(
            conn,
            severity_minor_limit_milli=3_000,
            severity_major_limit_milli=1_000,
            severity_sustained_minutes=60,
        )
    assert conn.execute("SELECT COUNT(*) FROM chambers").fetchone()[0] == 0


def test_stating_grading_later_grades_new_breaches_only(
    conn: sqlite3.Connection,
) -> None:
    _chamber(conn)
    chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-S1", actor="sam")
    old = _breach(conn, -17_000)
    assert old["severity"] == "ungraded"
    chambers_monitoring.record_reading(
        conn,
        sensor_code="FZ-01-S1",
        temp_milli=-20_000,
        recorded_at="2026-12-20T02:00:00Z",
        actor="sam",
    )
    updated = chambers.update_chamber(
        conn,
        "FZ-01",
        severity_minor_limit_milli=500,
        severity_major_limit_milli=2_000,
        severity_sustained_minutes=30,
        actor="sam",
    )
    assert updated["severity_grading_configured"] is True
    # Stored history keeps the meaning it had: still ungraded.
    assert chambers_monitoring.get_excursion(conn, old["id"])["severity"] == "ungraded"
    new = _breach(conn, -17_000, at="2026-12-20T03:00:00Z")
    assert new["severity"] == "major"


def test_deviation_severity_needs_stated_limits() -> None:
    assert (
        monitoring.deviation_severity(1_500, minor_limit_milli=1_000, major_limit_milli=3_000)
        == "major"
    )
    with pytest.raises(TypeError):
        monitoring.deviation_severity(1_500)  # type: ignore[call-arg]


def test_cli_chamber_add_requires_grading_thresholds(tmp_path: Path) -> None:
    db = str(tmp_path / "cli.db")
    with pytest.raises(SystemExit) as excinfo:
        main(
            [
                "--db",
                db,
                "chamber",
                "add",
                "FZ-01",
                "--name",
                "Freezer 1",
                "--kind",
                "freezer",
                "--min-temp",
                "-25",
                "--max-temp",
                "-18",
                "--target-temp",
                "-21",
            ]
        )
    assert excinfo.value.code == 2
    assert (
        main(
            [
                "--db",
                db,
                "chamber",
                "add",
                "FZ-01",
                "--name",
                "Freezer 1",
                "--kind",
                "freezer",
                "--min-temp",
                "-25",
                "--max-temp",
                "-18",
                "--target-temp",
                "-21",
                "--severity-minor-limit",
                "1",
                "--severity-major-limit",
                "3",
                "--severity-sustained-minutes",
                "60",
            ]
        )
        == 0
    )


def _product(conn: sqlite3.Connection, **kwargs: object) -> dict:
    catalog.create_customer(
        conn, code="ACME", name="Acme Foods", billing_terms_days=14, actor="sam"
    )
    return catalog.create_product(
        conn,
        customer_code="ACME",
        sku="PEAS",
        name="Frozen peas",
        temp_class="frozen",
        actor="sam",
        **kwargs,  # type: ignore[arg-type]
    )


def _lot_and_location(conn: sqlite3.Connection) -> int:
    _chamber(conn)
    conn.execute(
        "INSERT INTO locations (chamber_id, code, kind, capacity_units, status, "
        "created_at) VALUES (1, 'FZ-A01', 'pallet', 0, 'active', ?)",
        (T0,),
    )
    conn.commit()
    lot = inventory.create_lot(
        conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1", expiry_date="2027-06-01"
    )
    return int(lot["id"])


def test_unstated_product_is_refused_at_putaway_naming_the_choice(
    conn: sqlite3.Connection,
) -> None:
    created = _product(conn)
    assert created["allowed_chamber_kinds"] == []
    assert created["allowed_chamber_kinds_stated"] is False
    lot_id = _lot_and_location(conn)
    with pytest.raises(StateError, match="allowed chamber kinds"):
        inventory.add_stock(conn, lot_id=lot_id, location_code="FZ-A01", qty=5, actor="sam")


def test_operator_stated_kinds_override_the_suggestion_table(
    conn: sqlite3.Connection,
) -> None:
    # The operator states this frozen product may sit in a chiller
    # (for example a short staging step in their own procedure); the
    # built-in suggestion table would have refused it.
    created = _product(conn, allowed_chamber_kinds=["chiller"])
    assert created["allowed_chamber_kinds"] == ["chiller"]
    assert created["allowed_chamber_kinds_stated"] is True
    lot_id = _lot_and_location(conn)
    with pytest.raises(StateError, match="chiller"):
        inventory.add_stock(conn, lot_id=lot_id, location_code="FZ-A01", qty=5, actor="sam")
    updated = catalog.update_product(
        conn, "ACME", "PEAS", allowed_chamber_kinds=["freezer", "blast"], actor="sam"
    )
    assert updated["allowed_chamber_kinds"] == ["freezer", "blast"]
    placed = inventory.add_stock(conn, lot_id=lot_id, location_code="FZ-A01", qty=5, actor="sam")
    assert placed["qty_units"] == 5


def test_unknown_or_empty_allowed_kinds_are_refused(conn: sqlite3.Connection) -> None:
    catalog.create_customer(
        conn, code="ACME", name="Acme Foods", billing_terms_days=14, actor="sam"
    )
    for kinds in (["oven"], []):
        with pytest.raises(ValidationError, match="allowed chamber kinds"):
            catalog.create_product(
                conn,
                customer_code="ACME",
                sku="PEAS",
                name="Frozen peas",
                temp_class="frozen",
                allowed_chamber_kinds=kinds,
                actor="sam",
            )


def test_cli_product_add_requires_allowed_kinds(tmp_path: Path) -> None:
    db = str(tmp_path / "cli.db")
    assert (
        main(
            [
                "--db",
                db,
                "customer",
                "add",
                "ACME",
                "--name",
                "Acme Foods",
                "--terms-days",
                "14",
            ]
        )
        == 0
    )
    with pytest.raises(SystemExit) as excinfo:
        main(
            [
                "--db",
                db,
                "product",
                "add",
                "ACME",
                "PEAS",
                "--name",
                "Frozen peas",
                "--temp-class",
                "frozen",
            ]
        )
    assert excinfo.value.code == 2
    assert (
        main(
            [
                "--db",
                db,
                "product",
                "add",
                "ACME",
                "PEAS",
                "--name",
                "Frozen peas",
                "--temp-class",
                "frozen",
                "--allowed-chamber-kinds",
                "freezer,blast",
            ]
        )
        == 0
    )
