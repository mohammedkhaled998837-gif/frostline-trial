"""Deep boundary tests for training: expiry edges and the matrix."""

from __future__ import annotations

import calendar
import random
import sqlite3
from datetime import date, timedelta

import pytest

from frostline import labour, training, training_reports
from frostline.errors import ValidationError
from frostline.training_schema import apply_training_schema


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_training_schema(conn)
    labour.create_worker(conn, code="W-101", name="Omar Adel", role="driver")
    labour.create_worker(conn, code="W-102", name="Sara Nabil", role="driver")
    labour.create_worker(conn, code="W-103", name="Mina Samy", role="picker")
    training.create_course(
        conn,
        code="FLT-01",
        title="Forklift refresher",
        category="equipment",
        validity_months=12,
        duration_minutes=240,
        required_roles=["driver", "picker"],
    )
    return conn


def achieve(conn: sqlite3.Connection, worker: str, achieved: str, **kwargs: object) -> dict:
    return training.record_competency(
        conn,
        worker_code=worker,
        course_code="FLT-01",
        achieved_on=achieved,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("as_of", "status", "days_left"),
    [
        ("2026-12-30", "current", 31),
        ("2026-12-31", "expiring_soon", 30),
        ("2027-01-30", "expiring_soon", 0),
        ("2027-01-31", "expired", -1),
    ],
)
def test_competency_status_edges(
    warehouse: sqlite3.Connection, as_of: str, status: str, days_left: int
) -> None:
    achieve(warehouse, "W-101", "2026-01-30")  # expires 2027-01-30
    records = training.list_competencies(warehouse, "W-101", as_of=as_of)
    assert records[0]["expires_on"] == "2027-01-30"
    assert records[0]["status"] == status
    assert records[0]["days_left"] == days_left


@pytest.mark.parametrize(
    ("achieved", "validity", "expires"),
    [
        ("2026-01-31", 1, "2026-02-28"),
        ("2024-01-31", 1, "2024-02-29"),
        ("2026-10-31", 4, "2027-02-28"),
        ("2026-03-31", 1, "2026-04-30"),
        ("2026-12-15", 2, "2027-02-15"),
    ],
)
def test_expiry_month_clamping(
    warehouse: sqlite3.Connection, achieved: str, validity: int, expires: str
) -> None:
    training.create_course(
        warehouse,
        code="TMP-01",
        title="Temporary permit",
        validity_months=validity,
        duration_minutes=30,
    )
    record = training.record_competency(
        warehouse, worker_code="W-101", course_code="TMP-01", achieved_on=achieved
    )
    assert record["expires_on"] == expires


def test_matrix_ignores_future_achievements(warehouse: sqlite3.Connection) -> None:
    # An old expired record plus a renewal dated after the as-of day:
    # the matrix must judge the old one, not the future renewal.
    achieve(warehouse, "W-101", "2024-06-01")  # expired 2025-06-01
    achieve(warehouse, "W-101", "2026-06-01")
    report = training_reports.compliance_matrix(warehouse, as_of="2026-01-01")
    cell = next(row for row in report["rows"] if row["worker_code"] == "W-101")
    assert cell["status"] == "expired"
    assert cell["achieved_on"] == "2024-06-01"
    later = training_reports.compliance_matrix(warehouse, as_of="2026-06-01")
    cell = next(row for row in later["rows"] if row["worker_code"] == "W-101")
    assert cell["status"] == "current"


def test_matrix_bp_floors_and_expiring_counts_as_covered(
    warehouse: sqlite3.Connection,
) -> None:
    achieve(warehouse, "W-101", "2026-01-20")  # expiring soon at as-of
    report = training_reports.compliance_matrix(warehouse, as_of="2027-01-01")
    assert report["total_cells"] == 3
    assert report["counts"]["expiring_soon"] == 1
    assert report["counts"]["missing"] == 2
    # 1 of 3 covered = 3333.33 bp, floored, never rounded up.
    assert report["compliance_bp"] == 3333


def test_matrix_role_filter_case_and_unknown_role(warehouse: sqlite3.Connection) -> None:
    drivers = training_reports.compliance_matrix(warehouse, as_of="2026-01-01", role=" DRIVER ")
    assert drivers["total_cells"] == 2
    nobody = training_reports.compliance_matrix(warehouse, as_of="2026-01-01", role="manager")
    assert nobody["total_cells"] == 0
    assert nobody["compliance_bp"] is None
    assert nobody["rows"] == []


def test_expiry_alerts_zero_window_and_horizon_edge(warehouse: sqlite3.Connection) -> None:
    achieve(warehouse, "W-101", "2025-01-10")  # expires 2026-01-10
    achieve(warehouse, "W-102", "2025-01-11")  # expires 2026-01-11
    achieve(warehouse, "W-103", "2024-12-31")  # expired 2025-12-31
    zero = training_reports.expiry_alerts(warehouse, within_days=0, as_of="2026-01-10")
    # Zero window still lists the expired and the expiring-today.
    assert [a["worker_code"] for a in zero["alerts"]] == ["W-103", "W-101"]
    assert zero["alerts"][1]["days_left"] == 0
    assert zero["alerts"][1]["status"] == "expiring_soon"
    one = training_reports.expiry_alerts(warehouse, within_days=1, as_of="2026-01-10")
    # Horizon day itself is inclusive.
    assert [a["worker_code"] for a in one["alerts"]] == ["W-103", "W-101", "W-102"]


def test_expiry_alerts_calendar_edge(warehouse: sqlite3.Connection) -> None:
    achieve(warehouse, "W-101", "2026-01-10")
    report = training_reports.expiry_alerts(warehouse, within_days=3650, as_of="9999-12-31")
    assert report["alerts"][0]["worker_code"] == "W-101"
    assert report["alerts"][0]["status"] == "expired"


def test_expiry_alerts_window_bounds(warehouse: sqlite3.Connection) -> None:
    for bad in (-1, 3651, True):
        with pytest.raises(ValidationError):
            training_reports.expiry_alerts(
                warehouse,
                within_days=bad,
                as_of="2026-01-01",  # type: ignore[arg-type]
            )


def test_hours_half_up_and_period_edges(warehouse: sqlite3.Connection) -> None:
    training.create_course(
        warehouse,
        code="IND-01",
        title="Site induction",
        category="safety",
        validity_months=0,
        duration_minutes=25,
        assessment_required=False,
    )
    session = training.schedule_session(warehouse, course_code="IND-01", scheduled_on="2026-02-01")
    training.enrol_worker(warehouse, session["number"], "W-101")
    training.mark_attendance(warehouse, session["number"], "W-101", attended=True)
    training.complete_session(warehouse, session["number"])
    # Completion day is the scheduled day; both period edges include it.
    for start, end in (("2026-02-01", "2026-02-01"), ("2026-01-01", "2026-02-01")):
        report = training_reports.training_hours(warehouse, period_start=start, period_end=end)
        assert report["total_minutes"] == 25
        assert report["total_hours"] == 0.42  # 25/60 = 0.4166 -> 0.42
    outside = training_reports.training_hours(
        warehouse, period_start="2026-02-02", period_end="2026-02-28"
    )
    assert outside["total_minutes"] == 0


def test_session_capacity_and_score_bounds(warehouse: sqlite3.Connection) -> None:
    session = training.schedule_session(
        warehouse, course_code="FLT-01", scheduled_on="2026-02-10", capacity=1000
    )
    assert session["capacity"] == 1000
    with pytest.raises(ValidationError):
        training.schedule_session(
            warehouse, course_code="FLT-01", scheduled_on="2026-02-11", capacity=1001
        )
    with pytest.raises(ValidationError):
        training.schedule_session(
            warehouse, course_code="FLT-01", scheduled_on="2026-02-11", capacity=0
        )
    training.enrol_worker(warehouse, session["number"], "W-101")
    for bad_score in (-1, 101, True):
        with pytest.raises(ValidationError):
            training.mark_attendance(
                warehouse,
                session["number"],
                "W-101",
                attended=True,
                assessment="pass",
                score_percent=bad_score,  # type: ignore[arg-type]
            )
    marked = training.mark_attendance(
        warehouse, session["number"], "W-101", attended=True, assessment="pass", score_percent=0
    )
    assert marked["enrolments"][0]["status"] == "attended"
    assert marked["enrolments"][0]["score_percent"] == 0


def test_seeded_compliance_model(warehouse: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    workers = []
    for index in range(12):
        code = f"W-2{index:02d}"
        role = rng.choice(["driver", "picker", "manager"])
        labour.create_worker(warehouse, code=code, name=f"Worker {index}", role=role)
        workers.append((code, role))
    as_of = date(2026, 6, 1)
    expected: dict[tuple[str, str], str] = {}
    for code, role in workers:
        if role == "manager":
            continue
        if rng.random() < 0.25:
            expected[(code, "FLT-01")] = "missing"
            continue
        achieved = as_of - timedelta(days=rng.randrange(0, 900))
        achieve(warehouse, code, achieved.isoformat())
        last_day = calendar.monthrange(achieved.year + 1, achieved.month)[1]
        expires = date(achieved.year + 1, achieved.month, min(achieved.day, last_day))
        days_left = (expires - as_of).days
        expected[(code, "FLT-01")] = (
            "expired" if days_left < 0 else "expiring_soon" if days_left <= 30 else "current"
        )
    # The three fixture workers never achieved anything.
    for code in ("W-101", "W-102", "W-103"):
        expected[(code, "FLT-01")] = "missing"
    report = training_reports.compliance_matrix(warehouse, as_of=as_of.isoformat())
    cells = {(row["worker_code"], row["course_code"]): row["status"] for row in report["rows"]}
    assert cells == expected
    covered = sum(1 for status in expected.values() if status in ("current", "expiring_soon"))
    assert report["compliance_bp"] == covered * 10000 // len(expected)
    alerts = training_reports.expiry_alerts(warehouse, within_days=30, as_of=as_of.isoformat())
    assert {a["worker_code"] for a in alerts["alerts"]} == {
        code for (code, _), status in expected.items() if status in ("expired", "expiring_soon")
    }
