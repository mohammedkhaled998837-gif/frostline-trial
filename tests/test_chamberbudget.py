"""Service tests for monthly chamber energy budgets."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chamberbudget, chambers, energy
from frostline.chamberbudget_schema import apply_chamberbudget_schema
from frostline.energy_schema import apply_energy_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

MONTH = "2026-11"


def _chamber(conn: sqlite3.Connection, code: str) -> None:
    chambers.create_chamber(
        conn,
        code=code,
        name=f"Chamber {code}",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )


@pytest.fixture()
def bconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_chamberbudget_schema(conn)
    apply_energy_schema(conn)
    _chamber(conn, "FZ-01")
    _chamber(conn, "FZ-02")
    _chamber(conn, "CH-01")
    yield conn


def _meter_with_use(conn: sqlite3.Connection, chamber: str, meter: str, december_kwh: int) -> None:
    energy.create_meter(conn, code=meter, name=f"{chamber} meter", chamber_code=chamber)
    energy.record_reading(
        conn,
        meter,
        cumulative_milli_kwh=1_000_000,
        read_at="2026-11-01T00:00:00Z",
    )
    energy.record_reading(
        conn,
        meter,
        cumulative_milli_kwh=1_000_000 + december_kwh * 1000,
        read_at="2026-11-30T00:00:00Z",
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS chamber_energy_budgets")
    conn.commit()
    with pytest.raises(DatabaseError, match="chamber energy budget tables are missing"):
        chamberbudget.create_budget(conn, "FZ-01", MONTH, 9_000_000)
    apply_chamberbudget_schema(conn)
    apply_chamberbudget_schema(conn)  # second apply is a no-op


def test_create_conflict_validation_and_audit(bconn: sqlite3.Connection) -> None:
    created = chamberbudget.create_budget(
        bconn, "fz-01", MONTH, 9_000_500, note="  Winter  ", actor="ops"
    )
    assert created["chamber_code"] == "FZ-01"
    assert created["budget_kwh"] == "9000.5"
    assert created["alert_percent"] == 90
    assert created["note"] == "Winter"
    assert created["enabled"] is True
    with pytest.raises(ConflictError, match="already has"):
        chamberbudget.create_budget(bconn, "FZ-01", MONTH, 1_000_000)
    with pytest.raises(NotFoundError):
        chamberbudget.create_budget(bconn, "GHOST-01", MONTH, 1_000_000)
    for bad_month in ("2026-13", "2026-1", "Dec 2026", "0000-12"):
        with pytest.raises(ValidationError, match="period month"):
            chamberbudget.create_budget(bconn, "FZ-02", bad_month, 1_000_000)
    with pytest.raises(ValidationError, match="budget must be"):
        chamberbudget.create_budget(bconn, "FZ-02", MONTH, 0)
    with pytest.raises(ValidationError, match="alert percent"):
        chamberbudget.create_budget(bconn, "FZ-02", MONTH, 1_000_000, alert_percent=201)
    with pytest.raises(ValidationError, match="alert percent"):
        chamberbudget.create_budget(
            bconn,
            "FZ-02",
            MONTH,
            1_000_000,
            alert_percent=True,  # type: ignore[arg-type]
        )
    audit = bconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'chamber_energy_budget'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("chamber_budget.created", "FZ-01/2026-11")
    ]


def test_update_noop_delete_and_list_filters(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    chamberbudget.create_budget(bconn, "FZ-01", "2027-01", 8_000_000, enabled=False)
    chamberbudget.create_budget(bconn, "CH-01", MONTH, 5_000_000)
    noop = chamberbudget.update_budget(bconn, "FZ-01", MONTH, budget_milli_kwh=9_000_000)
    assert noop["changed"] == []
    changed = chamberbudget.update_budget(
        bconn, "FZ-01", MONTH, budget_milli_kwh=10_000_000, alert_percent=80
    )
    assert changed["changed"] == ["budget_milli_kwh", "alert_percent"]
    assert [b["chamber_code"] for b in chamberbudget.list_budgets(bconn, period_month=MONTH)] == [
        "CH-01",
        "FZ-01",
    ]
    assert [
        b["period_month"]
        for b in chamberbudget.list_budgets(bconn, chamber_code="FZ-01", enabled=False)
    ] == ["2027-01"]
    assert chamberbudget.delete_budget(bconn, "CH-01", MONTH)["deleted"] is True
    with pytest.raises(NotFoundError):
        chamberbudget.get_budget(bconn, "CH-01", MONTH)


def test_variance_over_tight_unmetered_and_parked(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    chamberbudget.create_budget(bconn, "FZ-02", MONTH, 5_000_000)
    chamberbudget.create_budget(bconn, "CH-01", MONTH, 5_000_000)
    chamberbudget.create_budget(bconn, "FZ-01", "2026-10", 1_000_000, enabled=False)
    _meter_with_use(bconn, "FZ-01", "FZ1-METER", 10_000)
    _meter_with_use(bconn, "FZ-02", "FZ2-METER", 4_600)

    report = chamberbudget.variance_report(bconn, MONTH)
    assert [(row["chamber_code"], row["status"]) for row in report] == [
        ("FZ-01", "over"),
        ("FZ-02", "tight"),
        ("CH-01", "unmetered"),
    ]
    over, tight, unmetered = report
    assert over["actual_kwh"] == "10000"
    assert over["variance_milli_kwh"] == -1_000_000
    assert over["variance_kwh"] == "-1000"
    assert over["percent_used_bp"] == 11_111
    assert over["complete"] is True
    assert tight["percent_used_bp"] == 9_200
    assert tight["variance_kwh"] == "400"
    assert unmetered["actual_milli_kwh"] is None
    assert unmetered["percent_used_bp"] is None
    assert unmetered["meter_count"] == 0
    # One chamber only, and a month with no budgets is empty.
    assert [
        r["chamber_code"] for r in chamberbudget.variance_report(bconn, MONTH, chamber_code="FZ-02")
    ] == ["FZ-02"]
    assert chamberbudget.variance_report(bconn, "2026-09") == []


def test_variance_within_after_ceiling_raise(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 20_000_000)
    _meter_with_use(bconn, "FZ-01", "FZ1-METER", 10_000)
    (row,) = chamberbudget.variance_report(bconn, MONTH)
    assert row["status"] == "within"
    assert row["percent_used_bp"] == 5_000
    assert row["variance_kwh"] == "10000"


def test_decommissioned_chamber_rules(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    chambers.update_chamber(bconn, "FZ-01", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        chamberbudget.create_budget(bconn, "FZ-01", "2027-01", 9_000_000)
    with pytest.raises(StateError, match="decommissioned"):
        chamberbudget.update_budget(bconn, "FZ-01", MONTH, budget_milli_kwh=10_000_000)
    # Rewording and parking stay open as history-keeping.
    reworded = chamberbudget.update_budget(bconn, "FZ-01", MONTH, note="closed out")
    assert reworded["changed"] == ["note"]
    parked = chamberbudget.update_budget(bconn, "FZ-01", MONTH, enabled=False)
    assert parked["enabled"] is False
    with pytest.raises(StateError, match="decommissioned"):
        chamberbudget.update_budget(bconn, "FZ-01", MONTH, enabled=True)


def test_corrupt_and_orphan_rows_fail_closed(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    bconn.execute(
        "UPDATE chamber_energy_budgets SET note = '  padded  ' WHERE chamber_code = 'FZ-01'"
    )
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberbudget.list_budgets(bconn)
    bconn.execute("UPDATE chamber_energy_budgets SET note = '' WHERE chamber_code = 'FZ-01'")
    bconn.execute(
        "INSERT INTO chamber_energy_budgets (chamber_code, period_month, budget_milli_kwh, "
        "alert_percent, note, enabled, created_at, created_by, updated_at, updated_by) "
        "VALUES ('GHOST-01', ?, 1000, 90, '', 1, '2026-12-01T00:00:00Z', 'ops', "
        "'2026-12-01T00:00:00Z', 'ops')",
        (MONTH,),
    )
    bconn.commit()
    with pytest.raises(NotFoundError):
        chamberbudget.list_budgets(bconn)
    # Delete stays the repair path for the orphan.
    assert chamberbudget.delete_budget(bconn, "GHOST-01", MONTH)["deleted"] is True
    assert [b["chamber_code"] for b in chamberbudget.list_budgets(bconn)] == ["FZ-01"]
