"""Adversarial review round 12: mapping, purchasing, cross-dock defects and race guards."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from frostline import (
    chambers,
    crossdock,
    crossdock_reports,
    mapping,
    mapping_reports,
    orders,
    purchasing,
    receiving,
)
from frostline import db as db_module
from frostline.errors import (
    FrostlineError,
    StateError,
    ValidationError,
)
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import today_utc
from helpers import seed_chamber, seed_customer, seed_location, seed_product

WINDOW = ("2026-12-20T00:00:00Z", "2026-12-22T00:00:00Z")
EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
TODAY = today_utc().isoformat()


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    seed_chamber(conn, "FZ-01", temp_max_milli=-15_000, target_milli=-20_000)
    seed_chamber(
        conn, "CH-01", kind="chiller", temp_min_milli=0, temp_max_milli=5_000, target_milli=2_000
    )
    chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-A")
    yield conn


def running_study(conn: sqlite3.Connection, *, chamber: str = "FZ-01") -> str:
    study = mapping.create_study(
        conn,
        chamber_code=chamber,
        window_start=WINDOW[0],
        window_end=WINDOW[1],
        tolerance_milli=20_000,
        min_readings=1,
    )
    number = str(study["number"])
    mapping.add_placement(conn, number, label="P1", logger_code="LOG-1")
    mapping.add_placement(conn, number, label="P2", logger_code="LOG-2")
    mapping.start_study(conn, number)
    return number


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    purchasing.create_supplier(conn, code="FILM-CO", name="Film Co", payment_terms_days=45)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    yield conn


def approved_po(conn: sqlite3.Connection, supplier: str = "FILM-CO") -> str:
    order = purchasing.create_purchase_order(
        conn,
        supplier_code=supplier,
        lines=[{"item_code": "FILM", "qty": 100, "unit_cents": 250}],
    )
    purchasing.approve_purchase_order(conn, str(order["number"]))
    return str(order["number"])


@pytest.fixture()
def xconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    chamber = seed_chamber(conn, "FZ1")
    seed_location(conn, chamber, "FZ-A01", kind="pallet", capacity_units=100)
    seed_location(conn, chamber, "FZ-Q01", kind="quarantine", capacity_units=50)
    seed_location(conn, chamber, "XD-LANE-1", kind="dock", capacity_units=50)
    acme = seed_customer(conn, "ACME")
    seed_product(conn, acme, "PEAS")
    crossdock.create_lane(conn, location_code="XD-LANE-1")
    yield conn


def staged_flow(conn: sqlite3.Connection, *, qty: int = 40, stage: int = 40) -> str:
    receipt = receiving.create_receipt(
        conn,
        reference="RCV-1",
        customer_code="ACME",
        lines=(
            ReceiptLineInput(sku="PEAS", lot_code="LOT-1", expected_qty=qty, expiry_date=EXPIRY),
        ),
    )
    line_id = int(receipt["lines"][0]["id"])  # type: ignore[index]
    receiving.arrive_receipt(conn, reference="RCV-1")
    receiving.start_receiving(conn, reference="RCV-1")
    flow = crossdock.plan_flow(
        conn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-1"
    )
    number = str(flow["number"])
    if stage:
        crossdock.stage_flow(conn, number=number, qty=stage)
    return number


def test_hot_and_cold_spots_with_zero_mean(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn, chamber="CH-01")
    mapping.import_readings(
        mconn,
        number,
        [
            {"label": "P1", "recorded_at": WINDOW[0], "temp_milli": 0},
            {"label": "P2", "recorded_at": WINDOW[0], "temp_milli": 4_000},
        ],
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["hot_spot"] == "P2"
    assert analysis["cold_spot"] == "P1"


def test_complete_study_verdict_not_stale_under_concurrent_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "race.db")
    conn = db_module.connect(path)
    other = db_module.connect(path)
    other.execute("PRAGMA busy_timeout = 0")
    try:
        seed_chamber(conn, "FZ-01", temp_max_milli=-15_000, target_milli=-20_000)
        number = running_study(conn)
        mapping.import_readings(
            conn,
            number,
            [
                {"label": "P1", "recorded_at": WINDOW[0], "temp_milli": -20_000},
                {"label": "P2", "recorded_at": WINDOW[0], "temp_milli": -20_000},
            ],
        )
        real_analyse = mapping_reports.analyse_study
        outcome: dict[str, bool] = {}

        def analyse_then_import(c: sqlite3.Connection, n: str) -> dict[str, object]:
            stale = real_analyse(c, n)
            try:
                mapping.import_readings(
                    other,
                    n,
                    [{"label": "P1", "recorded_at": "2026-12-21T00:00:00Z", "temp_milli": 0}],
                )
                outcome["imported"] = True
            except FrostlineError:
                outcome["imported"] = False
            return stale

        monkeypatch.setattr(mapping_reports, "analyse_study", analyse_then_import)
        completed = mapping.complete_study(conn, number)
        # Either the import was locked out, or the verdict saw it.
        assert not outcome["imported"] or completed["verdict"] == "fail"
    finally:
        conn.close()
        other.close()


def test_import_readings_hostile_rows(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn)
    with pytest.raises(ValidationError):
        mapping.import_readings(mconn, number, ["not-a-mapping"])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        mapping.import_readings(
            mconn,
            number,
            [{"label": 123, "recorded_at": WINDOW[0], "temp_milli": -20_000}],
        )
    with pytest.raises(ValidationError):
        mapping.import_readings(
            mconn,
            number,
            [{"label": "P1", "recorded_at": 123, "temp_milli": -20_000}],
        )
    row = {"label": "P1", "recorded_at": WINDOW[0], "temp_milli": -20_000}
    with pytest.raises(ValidationError, match="too many"):
        mapping.import_readings(mconn, number, (row for _ in range(100_001)))


def test_study_and_placement_hostile_inputs(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        mapping.create_study(
            mconn,
            chamber_code="FZ-01",
            window_start=123,
            window_end=WINDOW[1],  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        mapping.create_study(
            mconn,
            chamber_code="FZ-01",
            window_start=WINDOW[0],
            window_end=WINDOW[1],
            min_readings=10**12,
        )
    study = mapping.create_study(
        mconn, chamber_code="FZ-01", window_start=WINDOW[0], window_end=WINDOW[1]
    )
    with pytest.raises(ValidationError):
        mapping.add_placement(mconn, str(study["number"]), label="P1", height_mm=10**12)


def test_backdated_calibration_does_not_regress_sensor(mconn: sqlite3.Connection) -> None:
    mapping.record_calibration(
        mconn,
        "FZ-01-A",
        certificate_ref="CERT-NEW",
        as_found_milli=100,
        as_left_milli=50,
        calibrated_at="2026-12-20T00:00:00Z",
        tolerance_milli=500,
        interval_days=180,
    )
    mapping.record_calibration(
        mconn,
        "FZ-01-A",
        certificate_ref="CERT-OLD",
        as_found_milli=5_000,
        as_left_milli=5_000,
        calibrated_at="2026-01-01T00:00:00Z",
        tolerance_milli=500,
        interval_days=180,
    )
    sensor = mconn.execute(
        "SELECT status, last_calibrated_at, calibration_due_at FROM sensors WHERE code = 'FZ-01-A'"
    ).fetchone()
    assert sensor["status"] == "active"
    assert sensor["last_calibrated_at"] == "2026-12-20T00:00:00Z"
    assert sensor["calibration_due_at"] > "2027-01-01"


def test_calibration_hostile_inputs(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        mapping.set_calibration_plan(
            mconn,
            "FZ-01-A",
            interval_days=180,
            tolerance_milli=500,
            active="false",  # type: ignore[arg-type]
        )
    for bad in (123, ""):
        with pytest.raises(ValidationError):
            mapping.record_calibration(
                mconn,
                "FZ-01-A",
                certificate_ref="CERT-X",
                as_found_milli=0,
                as_left_milli=0,
                calibrated_at=bad,  # type: ignore[arg-type]
            )
    with pytest.raises(ValidationError):
        mapping.record_calibration(
            mconn,
            "FZ-01-A",
            certificate_ref="CERT-LATE",
            as_found_milli=0,
            as_left_milli=0,
            calibrated_at="9999-12-01T00:00:00Z",
            tolerance_milli=500,
            interval_days=3650,
        )


def test_mapping_report_hostile_inputs(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        mapping_reports.calibration_overdue(mconn, within_days=10**9)
    for bad in (123, ""):
        with pytest.raises(ValidationError):
            mapping_reports.calibration_overdue(mconn, as_of=bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        mapping_reports.uniformity_report(mconn, chamber_code=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        mapping_reports.drift_report(mconn, sensor_code=123)  # type: ignore[arg-type]


def test_match_unmatched_charges_respect_filters(pconn: sqlite3.Connection) -> None:
    film_po = approved_po(pconn, "FILM-CO")
    glove_po = approved_po(pconn, "GLOVE-CO")
    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="GLOVE-CO",
        invoice_number="G-1",
        purchase_order_number=glove_po,
        lines=[{"qty": 1, "unit_cents": 700, "description": "freight"}],
        issued_at=TODAY,
    )
    filtered = purchasing.three_way_match(pconn, purchase_order_number=film_po)
    assert filtered["unmatched_charges_cents"] == 0
    assert filtered["unmatched_charge_lines"] == 0
    by_supplier = purchasing.three_way_match(pconn, supplier_code="FILM-CO")
    assert by_supplier["unmatched_charges_cents"] == 0
    everything = purchasing.three_way_match(pconn)
    assert everything["unmatched_charges_cents"] == 700


def test_cancel_po_with_live_supplier_invoice_refused(pconn: sqlite3.Connection) -> None:
    number = approved_po(pconn)
    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="F-1",
        purchase_order_number=number,
        lines=[{"line_no": 1, "qty": 10, "unit_cents": 250}],
        issued_at=TODAY,
    )
    with pytest.raises(StateError, match="invoice"):
        purchasing.cancel_purchase_order(pconn, number)
    purchasing.void_supplier_invoice(pconn, "FILM-CO", "F-1")
    assert purchasing.cancel_purchase_order(pconn, number)["status"] == "cancelled"


def test_invoice_hostile_and_overflow_inputs(pconn: sqlite3.Connection) -> None:
    number = approved_po(pconn)
    with pytest.raises(ValidationError):
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="FILM-CO",
            invoice_number="F-LATE",
            purchase_order_number=number,
            lines=[{"line_no": 1, "qty": 1, "unit_cents": 1}],
            issued_at="9999-12-31",
        )
    with pytest.raises(ValidationError, match="too many"):
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="FILM-CO",
            invoice_number="F-MANY",
            purchase_order_number=number,
            lines=[{"qty": 1, "unit_cents": 1}] * 1001,
            issued_at=TODAY,
        )
    with pytest.raises(ValidationError):
        purchasing.create_purchase_order(
            pconn,
            supplier_code="FILM-CO",
            lines=[{"item_code": 123, "qty": 1, "unit_cents": 1}],
        )
    with pytest.raises(ValidationError):
        purchasing.create_purchase_order(pconn, supplier_code="FILM-CO", lines=None)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="too many"):
        purchasing.create_purchase_order(
            pconn,
            supplier_code="FILM-CO",
            lines=[{"item_code": "X", "qty": 1, "unit_cents": 1}] * 1001,
        )


def test_supplier_payment_rules(pconn: sqlite3.Connection) -> None:
    order = purchasing.create_purchase_order(
        pconn,
        supplier_code="FILM-CO",
        lines=[{"item_code": "RESIN", "qty": 200, "unit_cents": 100_000_000}],
    )
    purchasing.approve_purchase_order(pconn, str(order["number"]))
    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="F-BIG",
        purchase_order_number=str(order["number"]),
        lines=[{"line_no": 1, "qty": 200, "unit_cents": 100_000_000}],
        issued_at=TODAY,
    )
    for bad_paid in ("2000-01-01", ""):
        with pytest.raises(ValidationError):
            purchasing.record_supplier_payment(
                pconn, "FILM-CO", "F-BIG", amount_cents=1, paid_at=bad_paid
            )
    paid = purchasing.record_supplier_payment(
        pconn, "FILM-CO", "F-BIG", amount_cents=20_000_000_000, paid_at=TODAY
    )
    assert paid["status"] == "paid"


def test_purchasing_hostile_flags_and_dates(pconn: sqlite3.Connection) -> None:
    number = approved_po(pconn)
    with pytest.raises(ValidationError):
        purchasing.three_way_match(pconn, variances_only="false")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        purchasing.list_supplier_invoices(pconn, outstanding_only="false")  # type: ignore[arg-type]
    for bad in (123, ""):
        with pytest.raises(ValidationError):
            purchasing.create_purchase_order(
                pconn,
                supplier_code="FILM-CO",
                expected_at=bad,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            purchasing.receive_purchase_order(
                pconn,
                number,
                lines=[{"line_no": 1, "qty_received": 1}],
                at=bad,  # type: ignore[arg-type]
            )


def test_exception_hold_cannot_be_downgraded_to_short(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=40, stage=30)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 30)])
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    crossdock.report_exception(xconn, number=number, kind="damaged", note="crushed cases")
    with pytest.raises(StateError, match="exception"):
        crossdock.report_exception(xconn, number=number, kind="short", note="just short")
    with pytest.raises(StateError, match="hold"):
        crossdock.dispatch_flow(xconn, number=number)


def test_staging_damage_escalates_short_exception(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=40, stage=30)
    crossdock.report_exception(xconn, number=number, kind="short", note="truck short")
    flow = crossdock.stage_flow(
        xconn,
        number=number,
        damaged_qty=5,
        quarantine_location_code="FZ-Q01",
        damage_reason="torn film",
    )
    assert flow["exception_kind"] == "damaged"


def test_crossdock_hostile_flags(xconn: sqlite3.Connection) -> None:
    receipt = receiving.create_receipt(
        xconn,
        reference="RCV-1",
        customer_code="ACME",
        lines=(
            ReceiptLineInput(sku="PEAS", lot_code="LOT-1", expected_qty=10, expiry_date=EXPIRY),
        ),
    )
    line_id = int(receipt["lines"][0]["id"])  # type: ignore[index]
    receiving.arrive_receipt(xconn, reference="RCV-1")
    receiving.start_receiving(xconn, reference="RCV-1")
    flow = crossdock.plan_flow(
        xconn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-1", expected_qty=10
    )
    with pytest.raises(ValidationError):
        crossdock.stage_flow(
            xconn,
            number=str(flow["number"]),
            qty=10,
            allow_over="false",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        crossdock.stage_flow(
            xconn,
            number=str(flow["number"]),
            qty=10,
            allow_expired="false",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        crossdock.stage_flow(xconn, number=str(flow["number"]), qty=10, at="")
    crossdock.stage_flow(xconn, number=str(flow["number"]), qty=10)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    with pytest.raises(ValidationError):
        crossdock.allocate_flow(
            xconn,
            number=str(flow["number"]),
            order_reference="ORD-1",
            override_credit="false",  # type: ignore[arg-type]
        )


def test_lane_retire_with_planned_flow_refused(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn, qty=10, stage=0)
    with pytest.raises(StateError, match="open"):
        crossdock.set_lane_status(xconn, location_code="XD-LANE-1", status="retired")


def test_cancel_flow_with_damaged_units_refused(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=40, stage=0)
    crossdock.stage_flow(
        xconn,
        number=number,
        damaged_qty=5,
        quarantine_location_code="FZ-Q01",
        damage_reason="torn film",
    )
    crossdock.resolve_exception(xconn, number=number)
    with pytest.raises(StateError):
        crossdock.cancel_flow(xconn, number=number)


def test_crossdock_report_hostile_inputs(xconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        crossdock_reports.list_flows(xconn, limit="10")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        crossdock_reports.list_flows(xconn, offset="0")  # type: ignore[arg-type]
    for bad in (123, ""):
        with pytest.raises(ValidationError):
            crossdock_reports.lane_board(xconn, as_of=bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            crossdock_reports.throughput_report(xconn, since=bad, until=TODAY)  # type: ignore[arg-type]


def _race(path: str, fn: object) -> list[str]:
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        conn = db_module.connect(path)
        try:
            barrier.wait(timeout=10)
            fn(conn)  # type: ignore[operator]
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


def test_double_allocation_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "alloc.db")
    conn = db_module.connect(path)
    try:
        chamber = seed_chamber(conn, "FZ1")
        seed_location(conn, chamber, "XD-LANE-1", kind="dock", capacity_units=50)
        acme = seed_customer(conn, "ACME")
        seed_product(conn, acme, "PEAS")
        crossdock.create_lane(conn, location_code="XD-LANE-1")
        number = staged_flow(conn, qty=10, stage=10)
        orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    finally:
        conn.close()
    results = _race(
        path,
        lambda c: crossdock.allocate_flow(c, number=number, order_reference="ORD-1", qty=10),
    )
    assert results[0] != "ok"
    assert results[1] == "ok"


def test_double_supplier_payment_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "pay.db")
    conn = db_module.connect(path)
    try:
        purchasing.create_supplier(conn, code="FILM-CO", name="Film Co")
        number = approved_po(conn)
        purchasing.record_supplier_invoice(
            conn,
            supplier_code="FILM-CO",
            invoice_number="F-1",
            purchase_order_number=number,
            lines=[{"line_no": 1, "qty": 100, "unit_cents": 250}],
            issued_at=TODAY,
        )
    finally:
        conn.close()
    results = _race(
        path,
        lambda c: purchasing.record_supplier_payment(
            c, "FILM-CO", "F-1", amount_cents=25_000, paid_at=TODAY
        ),
    )
    assert results == ["ConflictError", "ok"]


def test_double_study_completion_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "study.db")
    conn = db_module.connect(path)
    try:
        seed_chamber(conn, "FZ-01", temp_max_milli=-15_000, target_milli=-20_000)
        number = running_study(conn)
        mapping.import_readings(
            conn,
            number,
            [
                {"label": "P1", "recorded_at": WINDOW[0], "temp_milli": -20_000},
                {"label": "P2", "recorded_at": WINDOW[0], "temp_milli": -20_100},
            ],
        )
    finally:
        conn.close()
    results = _race(path, lambda c: mapping.complete_study(c, number))
    assert results == ["StateError", "ok"]
