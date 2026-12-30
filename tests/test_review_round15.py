"""Adversarial review round 15: budgets, training, visitors.

Each defect test was proven failing against the round-15 code before
the fix; the race guards pin behaviour that was already sound.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    budgets,
    labour,
    sites,
    training,
    training_reports,
    visitors,
    visitors_reports,
)
from frostline import db as db_module
from frostline.commands_budgets import _read_import_rows
from frostline.errors import ConflictError, FrostlineError, StateError, ValidationError

ARRIVE = "2026-01-05T08:00:00Z"
DEPART = "2026-01-05T16:00:00Z"


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    sites.create_site(conn, code="NORTH", name="North depot")
    budgets.create_cost_centre(conn, code="HALL-A", name="Chamber hall A", site_code="NORTH")
    for code, role in (("W-101", "driver"), ("W-102", "driver"), ("W-103", "picker")):
        labour.create_worker(conn, code=code, name=f"Worker {code}", role=role)
    yield conn


def approved_budget(conn: sqlite3.Connection) -> None:
    budgets.create_budget(conn, year=2027)
    budgets.set_annual_line(
        conn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=120_000
    )
    budgets.approve_budget(conn, 2027)


def make_course(conn: sqlite3.Connection, **kwargs: object) -> dict[str, Any]:
    defaults: dict[str, object] = {
        "code": "FLT-01",
        "title": "Forklift refresher",
        "category": "equipment",
        "validity_months": 36,
        "required_roles": ["driver"],
    }
    defaults.update(kwargs)
    return training.create_course(conn, **defaults)  # type: ignore[arg-type]


def approved_company(conn: sqlite3.Connection, code: str = "COOLFIX") -> dict[str, Any]:
    visitors.register_company(
        conn, code=code, name="CoolFix Refrigeration", insurance_expiry="2026-12-31"
    )
    return visitors.approve_company(conn, code)


def booked_visit(conn: sqlite3.Connection, **kwargs: object) -> dict[str, Any]:
    defaults: dict[str, object] = {
        "visitor_name": "Sam Reed",
        "host": "jo",
        "purpose": "Compressor service",
        "company_code": "COOLFIX",
        "site_code": "NORTH",
        "expected_from": ARRIVE,
        "expected_until": DEPART,
    }
    defaults.update(kwargs)
    return visitors.pre_register(conn, **defaults)  # type: ignore[arg-type]


# -- budgets ----------------------------------------------------------


def test_cost_centre_site_code_hostile_types_are_typed(rconn: sqlite3.Connection) -> None:
    for hostile in ("", "   ", 0, False, 123, ["NORTH"]):
        with pytest.raises(ValidationError, match="site code"):
            budgets.create_cost_centre(
                rconn,
                code="HALL-B",
                name="Hall B",
                site_code=hostile,  # type: ignore[arg-type]
            )


def test_import_actuals_falsy_reference_cannot_bypass_dedupe(
    rconn: sqlite3.Connection,
) -> None:
    approved_budget(rconn)
    row = {
        "centre": "HALL-A",
        "category": "ENERGY",
        "month": 1,
        "amount_cents": 500,
        "reference": False,
    }
    with pytest.raises(ValidationError, match="actual row 1"):
        budgets.import_actuals(rconn, year=2027, rows=[row, dict(row)])
    assert budgets.list_actuals(rconn, year=2027) == []
    with pytest.raises(ValidationError, match="actual row 1"):
        budgets.import_actuals(
            rconn,
            year=2027,
            rows=[{**row, "reference": "REF-1", "note": 0}],
        )


def test_import_csv_unicode_and_underscore_numbers_refused(tmp_path: Path) -> None:
    path = tmp_path / "actuals.csv"
    path.write_text(
        "centre,category,month,amount_cents\nHALL-A,ENERGY,١,١٠٠\n",  # noqa: RUF001
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="whole numbers"):
        _read_import_rows(str(path))
    path.write_text(
        "centre,category,month,amount_cents\nHALL-A,ENERGY,1,1_000\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="whole numbers"):
        _read_import_rows(str(path))


def test_import_csv_extra_columns_and_bad_encoding_typed(tmp_path: Path) -> None:
    path = tmp_path / "actuals.csv"
    path.write_text(
        "centre,category,month,amount_cents\nHALL-A,ENERGY,1,100,surprise\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="import line 2"):
        _read_import_rows(str(path))
    path.write_bytes(b"centre,category,month,amount_cents\nHALL-A,ENERGY,1,\xff\n")
    with pytest.raises(ValidationError, match="cannot read import file"):
        _read_import_rows(str(path))


def test_import_csv_row_cap_enforced_by_reader(tmp_path: Path) -> None:
    path = tmp_path / "actuals.csv"
    lines = ["centre,category,month,amount_cents"]
    lines += [f"HALL-A,ENERGY,1,100,REF-{index}" for index in range(10_001)]
    # References need their header to be meaningful; the cap fires first.
    lines[0] += ",reference"
    path.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(ValidationError, match="capped"):
        _read_import_rows(str(path))


# -- training ---------------------------------------------------------


def test_record_competency_on_retired_course_refused(rconn: sqlite3.Connection) -> None:
    make_course(rconn)
    training.retire_course(rconn, "FLT-01")
    with pytest.raises(StateError, match="retired"):
        training.record_competency(
            rconn, worker_code="W-101", course_code="FLT-01", achieved_on="2026-01-05"
        )
    with pytest.raises(StateError, match="retired"):
        training.set_course_roles(rconn, "FLT-01", required_roles=["picker"])


def test_score_without_assessment_course_refused(rconn: sqlite3.Connection) -> None:
    make_course(rconn, assessment_required=False)
    session = training.schedule_session(
        rconn, course_code="FLT-01", scheduled_on="2026-02-10", capacity=2
    )
    training.enrol_worker(rconn, session["number"], "W-101")
    with pytest.raises(ValidationError, match="does not require an assessment"):
        training.mark_attendance(rconn, session["number"], "W-101", attended=True, score_percent=88)


def test_expiry_alerts_calendar_edge_does_not_overflow(rconn: sqlite3.Connection) -> None:
    make_course(rconn)
    report = training_reports.expiry_alerts(rconn, within_days=3650, as_of="9999-12-31")
    assert report["alerts"] == []


def test_session_completion_clears_manual_certificate_ref(
    rconn: sqlite3.Connection,
) -> None:
    make_course(rconn)
    training.record_competency(
        rconn,
        worker_code="W-101",
        course_code="FLT-01",
        achieved_on="2026-02-10",
        certificate_ref="EXT-99",
        note="external paper",
    )
    session = training.schedule_session(
        rconn, course_code="FLT-01", scheduled_on="2026-02-10", capacity=2
    )
    training.enrol_worker(rconn, session["number"], "W-101")
    training.mark_attendance(rconn, session["number"], "W-101", attended=True, assessment="pass")
    training.complete_session(rconn, session["number"], completed_on="2026-02-10")
    record = training.list_competencies(rconn, "W-101", as_of="2026-02-11")[0]
    assert record["source"] == "session"
    assert record["certificate_ref"] == ""
    assert record["note"] == ""


# -- visitors ---------------------------------------------------------


def test_hostile_falsy_timestamps_are_typed(rconn: sqlite3.Connection) -> None:
    approved_company(rconn)
    visit = booked_visit(rconn)
    number = str(visit["number"])
    for hostile in ("", 0, False, []):
        with pytest.raises(ValidationError, match="induction at"):
            visitors.acknowledge_induction(rconn, number, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError, match="checked in at"):
            visitors.check_in(
                rconn,
                number,
                badge_number="B-1",
                at=hostile,
                induction=True,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError, match="expected from"):
            booked_visit(rconn, expected_from=hostile)
        with pytest.raises(ValidationError, match="as of"):
            visitors_reports.on_site_report(rconn, as_of=hostile)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="insurance expiry"):
        visitors.register_company(
            rconn,
            code="OTHER",
            name="Other",
            insurance_expiry="",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError, match="company code"):
        booked_visit(rconn, company_code="")
    with pytest.raises(ValidationError, match="site code"):
        booked_visit(rconn, site_code="")


def test_expected_window_calendar_edge_typed(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="expected"):
        booked_visit(rconn, expected_from="9999-12-31T20:00:00Z", expected_until=None)


def test_badge_case_and_name_spacing_cannot_double_enter(
    rconn: sqlite3.Connection,
) -> None:
    approved_company(rconn)
    first = booked_visit(rconn)
    visitors.check_in(rconn, str(first["number"]), badge_number="b-1", at=ARRIVE, induction=True)
    second = booked_visit(rconn, visitor_name="Jo Bloggs")
    with pytest.raises(ConflictError, match="badge"):
        visitors.check_in(
            rconn, str(second["number"]), badge_number="B-1", at=ARRIVE, induction=True
        )
    same_person = booked_visit(rconn, visitor_name="Sam   Reed")
    with pytest.raises(ConflictError, match="already on site"):
        visitors.check_in(
            rconn, str(same_person["number"]), badge_number="B-2", at=ARRIVE, induction=True
        )


def test_visit_history_counts_cover_whole_period(rconn: sqlite3.Connection) -> None:
    approved_company(rconn)
    for index in range(3):
        booked_visit(rconn, visitor_name=f"Visitor {index}")
    report = visitors_reports.visit_history(
        rconn, period_start="2026-01-01", period_end="2026-01-31", limit=1
    )
    assert len(report["visits"]) == 1
    assert report["visit_count"] == 3
    assert report["counts_by_status"]["expected"] == 3


def test_on_site_as_of_before_check_in_lists_nobody(rconn: sqlite3.Connection) -> None:
    approved_company(rconn)
    visit = booked_visit(rconn)
    visitors.check_in(rconn, str(visit["number"]), badge_number="B-1", at=ARRIVE, induction=True)
    report = visitors_reports.on_site_report(rconn, as_of="2026-01-05T07:00:00Z")
    assert report["on_site_count"] == 0
    report = visitors_reports.overstay_report(rconn, as_of="2026-01-05T07:00:00Z")
    assert report["overstay_count"] == 0


# -- races (already sound; guards) ------------------------------------


def _race(path: str, fn: Any) -> list[str]:
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        conn = db_module.connect(path)
        try:
            barrier.wait(timeout=10)
            fn(conn)
            results.append("ok")
        except FrostlineError as exc:
            results.append(type(exc).__name__)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return sorted(results)


def test_double_approve_and_lock_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "budget.db")
    conn = db_module.connect(path)
    try:
        budgets.create_cost_centre(conn, code="HALL-A", name="Hall A")
        budgets.create_budget(conn, year=2027)
        budgets.set_line(
            conn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=100,
        )
    finally:
        conn.close()
    assert _race(path, lambda c: budgets.approve_budget(c, 2027)) == ["StateError", "ok"]
    assert _race(path, lambda c: budgets.lock_budget(c, 2027)) == ["StateError", "ok"]


def test_double_enrol_last_seat_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "training.db")
    conn = db_module.connect(path)
    try:
        labour.create_worker(conn, code="W-101", name="Omar", role="driver")
        labour.create_worker(conn, code="W-102", name="Sara", role="driver")
        make_course(conn)
        session = training.schedule_session(
            conn, course_code="FLT-01", scheduled_on="2026-02-10", capacity=1
        )
        number = str(session["number"])
    finally:
        conn.close()
    codes = iter(["W-101", "W-102"])
    lock = threading.Lock()

    def enrol(c: sqlite3.Connection) -> None:
        with lock:
            code = next(codes)
        training.enrol_worker(c, number, code)

    assert _race(path, enrol) == ["ConflictError", "ok"]


def test_double_badge_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "visitors.db")
    conn = db_module.connect(path)
    try:
        sites.create_site(conn, code="NORTH", name="North depot")
        approved_company(conn)
        first = booked_visit(conn)
        second = booked_visit(conn, visitor_name="Jo Bloggs")
        numbers = iter([str(first["number"]), str(second["number"])])
    finally:
        conn.close()
    lock = threading.Lock()

    def check_in(c: sqlite3.Connection) -> None:
        with lock:
            number = next(numbers)
        visitors.check_in(c, number, badge_number="B-1", at=ARRIVE, induction=True)

    assert _race(path, check_in) == ["ConflictError", "ok"]
