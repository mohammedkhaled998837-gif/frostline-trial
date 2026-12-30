"""Round-7 adversarial review: labour, dock, tempering billing.

Each test pins an invariant those domains claim: only active workers
start work, a door holds one truck at a time, detention and
punctuality are judged on real timestamps (seconds included), list
limits and reference codes are typed at the boundary, reports work
at the end of representable time, and a tempering job is claimed
only by its own customer's invoice. Concurrency cases use the
round-4 sync-hook harness so the dangerous interleaving is forced.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import (
    billing,
    billing_invoices,
    dock,
    dock_reports,
    labour,
    labour_reports,
    labour_tasks,
    sites,
    tempering,
)
from frostline import db as db_module
from frostline.billing_invoice_store import persist_draft_invoice
from frostline.errors import ConflictError, StateError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

DAY = "2026-12-20"


def make_worker(conn: sqlite3.Connection, code: str = "W-01") -> None:
    labour.create_worker(conn, code=code, name="Sam Picker", hourly_rate_cents=1850)


def make_task(conn: sqlite3.Connection, **kwargs: object) -> dict:
    defaults: dict[str, object] = {"kind": "pick", "title": "Pick", "planned_minutes": 45}
    defaults.update(kwargs)
    return labour_tasks.create_task(conn, **defaults)  # type: ignore[arg-type]


def dock_seed(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")


def book(
    conn: sqlite3.Connection,
    start: str = f"{DAY}T08:00:00Z",
    end: str = f"{DAY}T10:00:00Z",
    **kwargs: object,
) -> dict:
    return dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=start,
        window_end=end,
        **kwargs,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- labour


def test_suspended_or_left_worker_cannot_start_assigned_task(
    conn: sqlite3.Connection,
) -> None:
    make_worker(conn)
    first = make_task(conn)
    labour_tasks.assign_task(conn, first["id"], "W-01")
    labour.set_worker_status(conn, "W-01", "suspended")
    with pytest.raises(StateError, match="suspended"):
        labour_tasks.start_task(conn, first["id"], started_at=f"{DAY}T07:00:00Z")
    labour.set_worker_status(conn, "W-01", "left")
    with pytest.raises(StateError, match="left"):
        labour_tasks.start_task(conn, first["id"], started_at=f"{DAY}T07:00:00Z")
    assert labour_tasks.get_task(conn, first["id"])["status"] == "assigned"


def test_windowed_task_cannot_start_outside_its_window(
    conn: sqlite3.Connection,
) -> None:
    make_worker(conn)
    task = make_task(conn, window_start=f"{DAY}T07:00:00Z", window_end=f"{DAY}T08:00:00Z")
    labour_tasks.assign_task(conn, task["id"], "W-01")
    with pytest.raises(ValidationError, match="window"):
        labour_tasks.start_task(conn, task["id"], started_at=f"{DAY}T06:59:59Z")
    with pytest.raises(ValidationError, match="window"):
        labour_tasks.start_task(conn, task["id"], started_at=f"{DAY}T08:00:01Z")
    started = labour_tasks.start_task(conn, task["id"], started_at=f"{DAY}T07:00:00Z")
    assert started["status"] == "in_progress"


def test_labour_arithmetic_inputs_are_bounded(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        labour.create_worker(conn, code="W-99", name="Rich", hourly_rate_cents=10**15)
    make_worker(conn)
    with pytest.raises(ValidationError):
        labour.update_worker(conn, "W-01", hourly_rate_cents=10**15)
    with pytest.raises(ValidationError):
        labour.create_shift(
            conn,
            "W-01",
            starts_at=f"{DAY}T06:00:00Z",
            ends_at=f"{DAY}T14:00:00Z",
            standard_minutes=10**9,
            overtime_multiplier_bps=15000,
        )
    task = make_task(conn)
    labour_tasks.assign_task(conn, task["id"], "W-01")
    labour_tasks.start_task(conn, task["id"], started_at=f"{DAY}T07:00:00Z")
    with pytest.raises(ValidationError):
        labour_tasks.complete_task(
            conn,
            task["id"],
            actual_minutes=10**12,
            completed_at=f"{DAY}T08:00:00Z",
        )
    with pytest.raises(ValidationError):
        labour_tasks.complete_task(conn, task["id"], completed_at="2026-12-28T07:00:01Z")


def test_labour_reports_reject_noncanonical_dates(conn: sqlite3.Connection) -> None:
    make_worker(conn)
    labour.create_shift(
        conn,
        "W-01",
        starts_at=f"{DAY}T06:00:00Z",
        ends_at=f"{DAY}T14:00:00Z",
        standard_minutes=480,
        overtime_multiplier_bps=15000,
    )
    # Only YYYY-MM-DD is a date, on every Python version: the compact
    # form date.fromisoformat learned in 3.11 is rejected here too,
    # so report bounds never depend on the interpreter.
    with pytest.raises(ValidationError):
        labour_reports.labour_cost(conn, since="20261220", until="20261220")
    report = labour_reports.labour_cost(conn, since=DAY, until=DAY)
    assert report["shifts"] == 1
    assert report["pay_cents"] > 0


def test_task_reference_fields_are_typed(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        make_task(conn, reference_kind=123, reference_code="ORD-1")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        make_task(conn, reference_kind="order", reference_code=123)  # type: ignore[arg-type]


# ------------------------------------------------------------------ dock


def test_dock_list_limits_are_typed(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    book(conn)
    for bad in (-1, 0, True, "10", 1.5):
        with pytest.raises(ValidationError):
            dock_reports.list_doors(conn, limit=bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            dock_reports.list_carriers(conn, limit=bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            dock_reports.list_appointments(conn, limit=bad)  # type: ignore[arg-type]
    assert len(dock_reports.list_appointments(conn, limit=1)) == 1


def test_dock_reports_at_end_of_time(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    book(conn, start="9999-12-31T08:00:00Z", end="9999-12-31T10:00:00Z")
    utilization = dock_reports.door_utilization(conn, since="9999-12-31", until="9999-12-31")
    assert utilization["period_minutes"] == 24 * 60
    assert utilization["doors"][0]["booked_minutes"] == 120
    assert len(dock_reports.list_appointments(conn, on_date="9999-12-31")) == 1
    punctuality = dock_reports.carrier_punctuality(conn, since="9999-12-31", until="9999-12-31")
    assert punctuality["carriers"][0]["appointments"] == 1


def test_dock_reference_code_is_validated(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    with pytest.raises(ValidationError):
        book(conn, reference_kind="receipt", reference_code="=2+2 formula!")
    with pytest.raises(ValidationError):
        book(conn, reference_kind="receipt", reference_code=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        book(conn, reference_kind=123, reference_code="RCV-1")  # type: ignore[arg-type]


def test_dock_window_and_detention_rate_are_bounded(
    conn: sqlite3.Connection,
) -> None:
    dock_seed(conn)
    with pytest.raises(ValidationError):
        book(conn, end="2027-01-20T10:00:00Z")
    with pytest.raises(ValidationError):
        book(conn, detention_rate_cents_per_minute=10**12)


def test_second_truck_cannot_check_in_onto_occupied_door(
    conn: sqlite3.Connection,
) -> None:
    dock_seed(conn)
    first = book(conn)
    second = book(conn, start=f"{DAY}T10:00:00Z", end=f"{DAY}T12:00:00Z")
    dock.check_in(conn, first["number"], arrived_at=f"{DAY}T08:05:00Z")
    dock.start_loading(conn, first["number"], started_at=f"{DAY}T08:10:00Z")
    # Adjacent window, but the first truck is still physically on the
    # door past its window end: the door holds one truck at a time.
    with pytest.raises(ConflictError, match="still on"):
        dock.check_in(conn, second["number"], arrived_at=f"{DAY}T10:00:00Z")
    dock.complete(conn, first["number"], departed_at=f"{DAY}T10:20:00Z")
    checked = dock.check_in(conn, second["number"], arrived_at=f"{DAY}T10:21:00Z")
    assert checked["status"] == "checked_in"


def test_check_in_refused_at_closed_site(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    appt = book(conn)
    sites.set_site_status(conn, "MAIN", "closed")
    with pytest.raises(StateError, match="closed site"):
        dock.check_in(conn, appt["number"], arrived_at=f"{DAY}T08:05:00Z")


def test_detention_counts_partial_minutes(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    appt = book(conn, detention_rate_cents_per_minute=85)
    dock.check_in(conn, appt["number"], arrived_at=f"{DAY}T08:05:00Z")
    done = dock.complete(conn, appt["number"], departed_at=f"{DAY}T10:00:30Z")
    assert done["detention_minutes"] == 1
    assert done["detention_cents"] == 85


def test_punctuality_judges_seconds_not_truncated_minutes(
    conn: sqlite3.Connection,
) -> None:
    dock_seed(conn)
    early = book(conn)
    dock.check_in(conn, early["number"], arrived_at=f"{DAY}T07:44:30Z")
    dock.complete(conn, early["number"], departed_at=f"{DAY}T09:00:00Z")
    late = book(conn, start=f"{DAY}T11:00:00Z", end=f"{DAY}T12:00:00Z")
    dock.check_in(conn, late["number"], arrived_at=f"{DAY}T12:00:30Z")
    dock.complete(conn, late["number"], departed_at=f"{DAY}T12:30:00Z")
    report = dock_reports.carrier_punctuality(conn, since=DAY, until=DAY)
    carrier = report["carriers"][0]
    # 15m30s early is early; 30s past the window end is late.
    assert carrier["early"] == 1
    assert carrier["late"] == 1
    assert carrier["on_time"] == 0


def test_terminal_registry_status_is_idempotent(conn: sqlite3.Connection) -> None:
    dock_seed(conn)
    dock.set_door_status(conn, "DOCK-1", status="retired")
    assert dock.set_door_status(conn, "DOCK-1", status="retired")["status"] == "retired"
    with pytest.raises(StateError):
        dock.set_door_status(conn, "DOCK-1", status="active")
    dock.set_carrier_status(conn, "FASTHAUL", status="closed")
    assert dock.set_carrier_status(conn, "FASTHAUL", status="closed")["status"] == "closed"
    with pytest.raises(StateError):
        dock.set_carrier_status(conn, "FASTHAUL", status="active")


# ------------------------------------------------------- tempering billing


def tempering_seed(conn: sqlite3.Connection) -> int:
    chamber = seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    freezer = seed_chamber(conn, "FZ-01")
    location = seed_location(conn, freezer, "FZ-01-A1")
    acme = seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    peas = seed_product(conn, acme, "PEAS")
    lot = seed_lot(conn, peas, "LOT-1")
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=100)
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=1000,
    )
    job = tempering.schedule_job(
        conn,
        kind="blast_freeze",
        chamber_code="BLAST-1",
        lines=[(lot, 40)],
        target_core_milli=-18_000,
        planned_minutes=240,
        scheduled_start_at="2026-12-20T06:00:00Z",
        rate_cents_per_unit_hour=12,
    )
    tempering.start_job(conn, job["number"], at="2026-12-20T06:00:00Z")
    tempering.complete_job(
        conn, job["number"], achieved_core_milli=-19_000, at="2026-12-20T09:00:00Z"
    )
    return chamber


def test_tempering_claim_refuses_another_customers_invoice(
    conn: sqlite3.Connection,
) -> None:
    tempering_seed(conn)
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-12-01", period_end="2026-12-31"
    )
    assert preview["tempering_cents"] == 1440
    beta = billing.get_customer(conn, "BETA")
    # A stale/mismatched preview must not claim ACME's job onto
    # BETA's invoice; the whole draft rolls back.
    with pytest.raises(ConflictError, match="customer"):
        persist_draft_invoice(
            conn,
            customer=beta,
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    assert conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM tempering_job_billing").fetchone()["n"] == 0


def test_tempering_claim_refuses_duplicate_job_in_preview(
    conn: sqlite3.Connection,
) -> None:
    tempering_seed(conn)
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-12-01", period_end="2026-12-31"
    )
    preview["tempering_jobs"] = preview["tempering_jobs"] * 2
    acme = billing.get_customer(conn, "ACME")
    with pytest.raises(ConflictError):
        persist_draft_invoice(
            conn,
            customer=acme,
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    assert conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"] == 0


# ------------------------------------------------------------------ races


def test_concurrent_overlapping_shifts_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "labour.db"
    seed = db_module.connect(path)
    make_worker(seed)
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: labour.create_shift(
                c,
                "W-01",
                starts_at=f"{DAY}T06:00:00Z",
                ends_at=f"{DAY}T14:00:00Z",
                standard_minutes=480,
                overtime_multiplier_bps=15000,
            ),
            lambda c: labour.create_shift(
                c,
                "W-01",
                starts_at=f"{DAY}T10:00:00Z",
                ends_at=f"{DAY}T18:00:00Z",
                standard_minutes=480,
                overtime_multiplier_bps=15000,
            ),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM labour_shifts") == [(1,)]


def test_concurrent_task_starts_one_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "tasks.db"
    seed = db_module.connect(path)
    make_worker(seed)
    first = make_task(seed)
    second = make_task(seed)
    labour_tasks.assign_task(seed, first["id"], "W-01")
    labour_tasks.assign_task(seed, second["id"], "W-01")
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: labour_tasks.start_task(c, first["id"], started_at=f"{DAY}T07:00:00Z"),
            lambda c: labour_tasks.start_task(c, second["id"], started_at=f"{DAY}T07:00:00Z"),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM labour_tasks WHERE status = 'in_progress'") == [(1,)]


def test_concurrent_door_bookings_one_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "dock.db"
    seed = db_module.connect(path)
    dock_seed(seed)
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(path, [book, book])
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM dock_appointments") == [(1,)]


def test_concurrent_forced_invoices_claim_tempering_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "billing.db"
    seed = db_module.connect(path)
    tempering_seed(seed)
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: billing_invoices.generate_invoice(
                c,
                customer_code="ACME",
                period_start="2026-12-01",
                period_end="2026-12-31",
                force=True,
            ),
            lambda c: billing_invoices.generate_invoice(
                c,
                customer_code="ACME",
                period_start="2026-12-01",
                period_end="2026-12-31",
                force=True,
            ),
        ],
    )
    totals = sorted(int(o["total_cents"]) for o in outcomes if not isinstance(o, BaseException))
    assert totals[-1] == 1584  # exactly one invoice prices the job
    assert all(total in (0, 1584) for total in totals)
    assert query(path, "SELECT COUNT(*) FROM tempering_job_billing") == [(1,)]
    assert query(path, "SELECT COUNT(*) FROM invoice_lines WHERE kind = 'tempering'") == [(1,)]
