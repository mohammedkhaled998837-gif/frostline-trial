"""Service tests for training courses, sessions, and competencies."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import labour, training, training_reports
from frostline.errors import ConflictError, DatabaseError, StateError, ValidationError
from frostline.training_schema import TRAINING_TABLES, apply_training_schema


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_training_schema(conn)
    labour.create_worker(conn, code="W-101", name="Omar Adel", role="Driver")
    labour.create_worker(conn, code="W-102", name="Sara Nabil", role="driver")
    labour.create_worker(conn, code="W-103", name="Mina Samy", role="picker")
    return conn


def make_course(conn: sqlite3.Connection) -> dict:
    return training.create_course(
        conn,
        code="flt-01",
        title="Forklift refresher",
        category="equipment",
        validity_months=36,
        duration_minutes=240,
        required_roles=["Driver", "picker", "driver"],
    )


def test_course_roles_normalized_and_duplicate_refused(warehouse: sqlite3.Connection) -> None:
    course = make_course(warehouse)
    assert course["code"] == "FLT-01"
    assert course["required_roles"] == ["driver", "picker"]
    assert course["assessment_required"] is True
    with pytest.raises(ConflictError):
        make_course(warehouse)
    with pytest.raises(ValidationError):
        training.create_course(warehouse, code="X-1", title="Bad", validity_months=121)
    with pytest.raises(ValidationError):
        training.create_course(
            warehouse,
            code="X-2",
            title="Bad",
            assessment_required="yes",  # type: ignore[arg-type]
        )


def test_session_capacity_and_duplicate_enrolment(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    session = training.schedule_session(
        warehouse, course_code="FLT-01", scheduled_on="2026-02-10", capacity=1
    )
    assert session["number"].startswith("TRN-")
    assert session["seats_left"] == 1
    training.enrol_worker(warehouse, session["number"], "W-101")
    with pytest.raises(ConflictError):
        training.enrol_worker(warehouse, session["number"], "W-101")
    with pytest.raises(ConflictError, match="full"):
        training.enrol_worker(warehouse, session["number"], "W-102")
    # Freeing the seat lets the next worker in; re-enrolling after
    # cancelling reactivates the same enrolment row.
    training.cancel_enrolment(warehouse, session["number"], "W-101")
    training.enrol_worker(warehouse, session["number"], "W-102")
    shown = training.get_session(warehouse, session["number"])
    assert shown["enrolled_count"] == 1
    assert shown["seats_left"] == 0


def test_completion_mints_competencies_for_passes_only(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    session = training.schedule_session(
        warehouse, course_code="FLT-01", scheduled_on="2026-01-31", capacity=3
    )
    number = session["number"]
    for worker in ("W-101", "W-102", "W-103"):
        training.enrol_worker(warehouse, number, worker)
    training.mark_attendance(
        warehouse, number, "W-101", attended=True, assessment="pass", score_percent=88
    )
    training.mark_attendance(warehouse, number, "W-102", attended=True, assessment="fail")
    with pytest.raises(StateError, match="unmarked"):
        training.complete_session(warehouse, number)
    training.mark_attendance(warehouse, number, "W-103", attended=False)
    done = training.complete_session(warehouse, number)
    assert done["status"] == "completed"
    assert done["competent_workers"] == ["W-101"]
    records = training.list_competencies(warehouse, "W-101", as_of="2026-02-01")
    assert len(records) == 1
    assert records[0]["achieved_on"] == "2026-01-31"
    assert records[0]["expires_on"] == "2029-01-31"
    assert records[0]["source"] == "session"
    assert records[0]["status"] == "current"
    assert training.list_competencies(warehouse, "W-102", as_of="2026-02-01") == []
    with pytest.raises(StateError):
        training.complete_session(warehouse, number)


def test_attendance_only_course_and_assessment_refused(warehouse: sqlite3.Connection) -> None:
    training.create_course(
        warehouse,
        code="IND-01",
        title="Site induction",
        category="safety",
        validity_months=0,
        duration_minutes=90,
        assessment_required=False,
    )
    session = training.schedule_session(warehouse, course_code="IND-01", scheduled_on="2026-03-02")
    training.enrol_worker(warehouse, session["number"], "W-103")
    with pytest.raises(ValidationError, match="does not require"):
        training.mark_attendance(
            warehouse, session["number"], "W-103", attended=True, assessment="pass"
        )
    training.mark_attendance(warehouse, session["number"], "W-103", attended=True)
    training.complete_session(warehouse, session["number"])
    records = training.list_competencies(warehouse, "W-103", as_of="2030-01-01")
    assert records[0]["expires_on"] == ""
    assert records[0]["status"] == "current"
    assert records[0]["days_left"] is None


def test_absent_with_assessment_and_hostile_inputs(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    session = training.schedule_session(warehouse, course_code="FLT-01", scheduled_on="2026-02-10")
    training.enrol_worker(warehouse, session["number"], "W-101")
    with pytest.raises(ValidationError):
        training.mark_attendance(
            warehouse, session["number"], "W-101", attended=False, assessment="pass"
        )
    with pytest.raises(ValidationError):
        training.mark_attendance(
            warehouse,
            session["number"],
            "W-101",
            attended="yes",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        training.schedule_session(warehouse, course_code="FLT-01", scheduled_on="10/02/2026")


def test_manual_competency_expiry_derivation_and_override(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    record = training.record_competency(
        warehouse,
        worker_code="W-102",
        course_code="FLT-01",
        achieved_on="2024-02-29",
        certificate_ref="EXT-4417",
    )
    # 36 months from a leap day clamps to the month end.
    assert record["expires_on"] == "2027-02-28"
    assert record["source"] == "manual"
    with pytest.raises(ConflictError):
        training.record_competency(
            warehouse, worker_code="W-102", course_code="FLT-01", achieved_on="2024-02-29"
        )
    with pytest.raises(ValidationError):
        training.record_competency(
            warehouse,
            worker_code="W-102",
            course_code="FLT-01",
            achieved_on="2025-01-10",
            expires_on="2025-01-10",
        )


def test_renewal_latest_record_wins(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    training.record_competency(
        warehouse, worker_code="W-101", course_code="FLT-01", achieved_on="2022-01-15"
    )
    training.record_competency(
        warehouse, worker_code="W-101", course_code="FLT-01", achieved_on="2025-01-15"
    )
    records = training.list_competencies(warehouse, "W-101", as_of="2026-01-01")
    assert len(records) == 1
    assert records[0]["achieved_on"] == "2025-01-15"
    assert records[0]["status"] == "current"


def test_compliance_matrix_cells_and_bp(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    training.create_course(
        warehouse,
        code="FS-01",
        title="Food safety basics",
        category="food_safety",
        validity_months=12,
        required_roles=["picker"],
    )
    # W-101 current, W-102 expired, W-103 missing both required courses.
    training.record_competency(
        warehouse, worker_code="W-101", course_code="FLT-01", achieved_on="2025-06-01"
    )
    training.record_competency(
        warehouse, worker_code="W-102", course_code="FLT-01", achieved_on="2022-06-01"
    )
    report = training_reports.compliance_matrix(warehouse, as_of="2026-01-01")
    cells = {(row["worker_code"], row["course_code"]): row["status"] for row in report["rows"]}
    assert cells == {
        ("W-101", "FLT-01"): "current",
        ("W-102", "FLT-01"): "expired",
        ("W-103", "FLT-01"): "missing",
        ("W-103", "FS-01"): "missing",
    }
    assert report["total_cells"] == 4
    assert report["compliance_bp"] == 2500
    drivers = training_reports.compliance_matrix(warehouse, as_of="2026-01-01", role="Driver")
    assert drivers["total_cells"] == 2


def test_expiry_alerts_window_and_order(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    training.record_competency(
        warehouse, worker_code="W-101", course_code="FLT-01", achieved_on="2023-01-20"
    )  # expires 2026-01-20
    training.record_competency(
        warehouse, worker_code="W-102", course_code="FLT-01", achieved_on="2022-12-01"
    )  # expired 2025-12-01
    training.record_competency(
        warehouse, worker_code="W-103", course_code="FLT-01", achieved_on="2025-06-01"
    )  # expires 2028, outside window
    report = training_reports.expiry_alerts(warehouse, within_days=30, as_of="2026-01-01")
    assert [alert["worker_code"] for alert in report["alerts"]] == ["W-102", "W-101"]
    assert report["expired_count"] == 1
    assert report["expiring_count"] == 1
    assert report["alerts"][1]["days_left"] == 19


def test_training_hours_counts_attended_completed_only(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    session = training.schedule_session(
        warehouse, course_code="FLT-01", scheduled_on="2026-02-10", capacity=3
    )
    number = session["number"]
    for worker in ("W-101", "W-102", "W-103"):
        training.enrol_worker(warehouse, number, worker)
    training.mark_attendance(warehouse, number, "W-101", attended=True, assessment="pass")
    training.mark_attendance(warehouse, number, "W-102", attended=True, assessment="fail")
    training.mark_attendance(warehouse, number, "W-103", attended=False)
    training.complete_session(warehouse, number)
    report = training_reports.training_hours(
        warehouse, period_start="2026-02-01", period_end="2026-02-28"
    )
    assert report["total_attendances"] == 2
    assert report["total_minutes"] == 480
    assert report["total_hours"] == 8.0
    assert report["courses"][0]["passes"] == 1
    assert report["courses"][0]["fails"] == 1
    empty = training_reports.training_hours(
        warehouse, period_start="2026-03-01", period_end="2026-03-31"
    )
    assert empty["total_minutes"] == 0
    assert empty["workers"] == []


def test_retire_blocked_by_scheduled_session_then_ok(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    session = training.schedule_session(warehouse, course_code="FLT-01", scheduled_on="2026-02-10")
    with pytest.raises(StateError, match="scheduled sessions"):
        training.retire_course(warehouse, "FLT-01")
    training.cancel_session(warehouse, session["number"], reason="trainer unavailable")
    retired = training.retire_course(warehouse, "FLT-01")
    assert retired["status"] == "retired"
    with pytest.raises(StateError, match="retired"):
        training.schedule_session(warehouse, course_code="FLT-01", scheduled_on="2026-03-01")
    # Retired courses leave the compliance matrix.
    report = training_reports.compliance_matrix(warehouse, as_of="2026-01-01")
    assert report["total_cells"] == 0
    assert report["compliance_bp"] is None


def test_left_worker_cannot_enrol(warehouse: sqlite3.Connection) -> None:
    make_course(warehouse)
    labour.create_worker(warehouse, code="W-199", name="Former Worker", role="driver")
    warehouse.execute("UPDATE labour_workers SET status = 'left' WHERE code = 'W-199'")
    warehouse.commit()
    session = training.schedule_session(warehouse, course_code="FLT-01", scheduled_on="2026-02-10")
    with pytest.raises(StateError, match="not active"):
        training.enrol_worker(warehouse, session["number"], "W-199")


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    apply_training_schema(conn)
    apply_training_schema(conn)  # second apply is a no-op
    for table in reversed(TRAINING_TABLES):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError, match="training tables are missing"):
        training.create_course(conn, code="X-1", title="Nope")
    apply_training_schema(conn)
    conn.execute("DROP TABLE training_competencies")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_training_schema(conn)
