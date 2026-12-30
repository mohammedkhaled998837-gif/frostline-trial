"""Adversarial review tests for chamber energy budgets (round 33)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chamberbudget, chambers, energy
from frostline.chamberbudget_schema import apply_chamberbudget_schema
from frostline.energy_schema import apply_energy_schema
from frostline.errors import DatabaseError, NotFoundError, ValidationError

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
    yield conn


def test_invalid_filters_refused_before_rows_are_judged(bconn: sqlite3.Connection) -> None:
    # No budgets at all: a nonsense chamber filter is still nonsense,
    # not an empty report.
    with pytest.raises(ValidationError, match="chamber code"):
        chamberbudget.variance_report(bconn, MONTH, chamber_code="not a code!")
    # A corrupt stored row does not mask a bad filter either: the
    # caller's mistake is judged before the database's.
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    bconn.execute("UPDATE chamber_energy_budgets SET note = '  padded  '")
    bconn.commit()
    with pytest.raises(ValidationError, match="chamber code"):
        chamberbudget.list_budgets(bconn, chamber_code="not a code!")
    with pytest.raises(ValidationError, match="period month"):
        chamberbudget.list_budgets(bconn, period_month="2026-13")


def test_meter_without_usable_readings_is_unmetered_not_zero(
    bconn: sqlite3.Connection,
) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    chamberbudget.create_budget(bconn, "FZ-02", MONTH, 9_000_000)
    # FZ-01 has a meter that has never been read; FZ-02's only
    # reading lands after the budget month. Neither says anything
    # about November, so neither may read as zero consumption.
    energy.create_meter(bconn, code="FZ1-METER", name="FZ-01 meter", chamber_code="FZ-01")
    energy.create_meter(bconn, code="FZ2-METER", name="FZ-02 meter", chamber_code="FZ-02")
    energy.record_reading(
        bconn, "FZ2-METER", cumulative_milli_kwh=5_000_000, read_at="2026-12-15T00:00:00Z"
    )
    report = chamberbudget.variance_report(bconn, MONTH)
    assert [(row["chamber_code"], row["status"]) for row in report] == [
        ("FZ-01", "unmetered"),
        ("FZ-02", "unmetered"),
    ]
    for row in report:
        assert row["actual_milli_kwh"] is None
        assert row["percent_used_bp"] is None
        assert row["meter_count"] == 1
        assert row["complete"] is False


def test_corrupt_meter_readings_fail_closed(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", MONTH, 9_000_000)
    energy.create_meter(bconn, code="FZ1-METER", name="FZ-01 meter", chamber_code="FZ-01")
    meter_id = bconn.execute("SELECT id FROM energy_meters WHERE code = 'FZ1-METER'").fetchone()[
        "id"
    ]
    insert = (
        "INSERT INTO energy_meter_readings (meter_id, read_at, cumulative_milli_kwh, "
        "reading_kind, note, actor, created_at) VALUES (?, ?, ?, ?, '', 'ops', "
        "'2026-11-01T00:00:00Z')"
    )
    # A non-numeric dial value must not escape as a raw ValueError.
    bconn.execute(insert, (meter_id, "2026-11-01T00:00:00Z", "not-a-dial", "normal"))
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberbudget.variance_report(bconn, MONTH)
    bconn.execute("DELETE FROM energy_meter_readings")
    # A garbage reading stamp must not be silently ordered by string.
    bconn.execute(insert, (meter_id, "whenever", 1_000_000, "normal"))
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        chamberbudget.variance_report(bconn, MONTH)
    bconn.execute("DELETE FROM energy_meter_readings")
    bconn.commit()


def test_noop_update_does_not_present_an_orphan(bconn: sqlite3.Connection) -> None:
    bconn.execute(
        "INSERT INTO chamber_energy_budgets (chamber_code, period_month, budget_milli_kwh, "
        "alert_percent, note, enabled, created_at, created_by, updated_at, updated_by) "
        "VALUES ('GHOST-01', ?, 1000, 90, '', 1, '2026-11-01T00:00:00Z', 'ops', "
        "'2026-11-01T00:00:00Z', 'ops')",
        (MONTH,),
    )
    bconn.commit()
    with pytest.raises(NotFoundError):
        chamberbudget.get_budget(bconn, "GHOST-01", MONTH)
    # The same row may not become real through a no-op update.
    with pytest.raises(NotFoundError):
        chamberbudget.update_budget(bconn, "GHOST-01", MONTH, budget_milli_kwh=1000)
    # Delete remains the repair path.
    assert chamberbudget.delete_budget(bconn, "GHOST-01", MONTH)["deleted"] is True


def test_calendar_edge_and_decommissioned_noop_guards(bconn: sqlite3.Connection) -> None:
    chamberbudget.create_budget(bconn, "FZ-01", "9999-12", 9_000_000)
    energy.create_meter(bconn, code="FZ1-METER", name="FZ-01 meter", chamber_code="FZ-01")
    meter_id = bconn.execute("SELECT id FROM energy_meters WHERE code = 'FZ1-METER'").fetchone()[
        "id"
    ]
    bconn.execute(
        "INSERT INTO energy_meter_readings (meter_id, read_at, cumulative_milli_kwh, "
        "reading_kind, note, actor, created_at) VALUES (?, '9999-12-01T00:00:00Z', "
        "1000000, 'normal', '', 'ops', '9999-12-01T00:00:00Z')",
        (meter_id,),
    )
    bconn.commit()
    # The closing boundary of December 9999 is unrepresentable; the
    # refusal is typed, never a raw OverflowError.
    with pytest.raises(ValidationError, match="calendar"):
        chamberbudget.variance_report(bconn, "9999-12")
    # A no-op update on a decommissioned chamber's recorded budget
    # stays readable history, exactly like get.
    chamberbudget.create_budget(bconn, "FZ-02", MONTH, 9_000_000)
    chambers.update_chamber(bconn, "FZ-02", status="decommissioned")
    noop = chamberbudget.update_budget(bconn, "FZ-02", MONTH, budget_milli_kwh=9_000_000)
    assert noop["changed"] == []
