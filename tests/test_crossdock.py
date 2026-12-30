"""Service tests for cross-dock lanes, flows, allocation, and dispatch."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import crossdock, crossdock_reports, orders, receiving
from frostline.crossdock_schema import apply_crossdock_schema
from frostline.errors import (
    CapacityError,
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import today_utc
from helpers import seed_chamber, seed_customer, seed_location, seed_product

EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
# Flow events are stamped at fixed clock times, so anchor them to
# yesterday: today at 08:00Z is still in the future when the suite
# runs in the morning, and future stamps are refused.
FLOW_DAY = (today_utc() - timedelta(days=1)).isoformat()


@pytest.fixture()
def xconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_crossdock_schema(conn)
    chamber = seed_chamber(conn, "FZ1")
    seed_location(conn, chamber, "FZ-A01", kind="pallet", capacity_units=100)
    seed_location(conn, chamber, "FZ-Q01", kind="quarantine", capacity_units=50)
    seed_location(conn, chamber, "XD-LANE-1", kind="dock", capacity_units=50)
    seed_location(conn, chamber, "XD-LANE-2", kind="dock", capacity_units=0)
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    seed_product(conn, acme, "PEAS")
    seed_product(conn, beta, "CORN")
    crossdock.create_lane(conn, location_code="XD-LANE-1", dwell_sla_minutes=180)
    crossdock.create_lane(conn, location_code="XD-LANE-2")
    yield conn


def book_receipt(
    conn: sqlite3.Connection,
    reference: str = "RCV-1",
    *,
    qty: int = 40,
    customer: str = "ACME",
    sku: str = "PEAS",
    lot: str = "LOT-1",
    start: bool = True,
) -> int:
    receipt = receiving.create_receipt(
        conn,
        reference=reference,
        customer_code=customer,
        lines=(ReceiptLineInput(sku=sku, lot_code=lot, expected_qty=qty, expiry_date=EXPIRY),),
    )
    line_id = int(receipt["lines"][0]["id"])  # type: ignore[index]
    receiving.arrive_receipt(conn, reference=reference)
    if start:
        receiving.start_receiving(conn, reference=reference)
    return line_id


def planned_flow(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    line_id = book_receipt(conn, **kwargs)  # type: ignore[arg-type]
    return crossdock.plan_flow(
        conn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-1"
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("crossdock_flow_allocations", "crossdock_flows", "crossdock_lanes"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        crossdock.list_lanes(conn)
    apply_crossdock_schema(conn)
    apply_crossdock_schema(conn)  # idempotent
    assert crossdock.list_lanes(conn) == []
    conn.execute("DROP TABLE crossdock_flows")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_crossdock_schema(conn)


def test_lane_registry_rules(xconn: sqlite3.Connection) -> None:
    lane = crossdock.get_lane(xconn, "xd-lane-1")
    assert lane["dwell_sla_minutes"] == 180
    assert lane["staged_units"] == 0
    assert lane["utilization_bp"] == 0
    with pytest.raises(ConflictError):
        crossdock.create_lane(xconn, location_code="XD-LANE-1")
    with pytest.raises(ValidationError, match="dock locations"):
        crossdock.create_lane(xconn, location_code="FZ-A01")
    with pytest.raises(NotFoundError):
        crossdock.create_lane(xconn, location_code="NOPE")
    with pytest.raises(ValidationError):
        crossdock.create_lane(xconn, location_code="XD-LANE-2", dwell_sla_minutes=0)
    retired = crossdock.set_lane_status(xconn, location_code="XD-LANE-2", status="retired")
    assert retired["status"] == "retired"
    with pytest.raises(StateError, match="cannot reopen"):
        crossdock.set_lane_status(xconn, location_code="XD-LANE-2", status="active")


def test_plan_guards(xconn: sqlite3.Connection) -> None:
    line_id = book_receipt(xconn)
    orders.create_order(xconn, customer_code="BETA", reference="ORD-B", lines=[("CORN", 5)])
    with pytest.raises(ValidationError, match="belongs to BETA"):
        crossdock.plan_flow(
            xconn,
            receipt_reference="RCV-1",
            line_id=line_id,
            lane_code="XD-LANE-1",
            order_reference="ORD-B",
        )
    with pytest.raises(ValidationError, match="exceeds"):
        crossdock.plan_flow(
            xconn,
            receipt_reference="RCV-1",
            line_id=line_id,
            lane_code="XD-LANE-1",
            expected_qty=41,
        )
    flow = crossdock.plan_flow(
        xconn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-1"
    )
    assert str(flow["number"]).startswith("XD-")
    assert flow["status"] == "planned"
    assert flow["expected_qty"] == 40
    with pytest.raises(ConflictError, match="already has open"):
        crossdock.plan_flow(
            xconn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-2"
        )
    cancelled = crossdock.cancel_flow(xconn, number=str(flow["number"]), reason="truck rerouted")
    assert cancelled["status"] == "cancelled"
    # A cancelled flow frees the line for a fresh plan.
    again = crossdock.plan_flow(
        xconn, receipt_reference="RCV-1", line_id=line_id, lane_code="XD-LANE-2"
    )
    assert again["lane_code"] == "XD-LANE-2"


def test_stage_allocate_dispatch_happy_path(xconn: sqlite3.Connection) -> None:
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 30)])
    line_id = book_receipt(xconn)
    flow = crossdock.plan_flow(
        xconn,
        receipt_reference="RCV-1",
        line_id=line_id,
        lane_code="XD-LANE-1",
        order_reference="ORD-1",
    )
    number = str(flow["number"])
    staged = crossdock.stage_flow(xconn, number=number, qty=40, at=f"{FLOW_DAY}T08:00:00Z")
    assert staged["status"] == "staged"
    assert staged["remaining_in_lane"] == 40
    assert staged["lot_code"] == "LOT-1"
    receipt = receiving.get_receipt(xconn, reference="RCV-1")
    assert receipt["lines"][0]["received_qty"] == 40  # type: ignore[index]

    allocated = crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    assert allocated["allocated_now"] == 30  # line short, not all 40
    assert allocated["available_to_allocate"] == 10
    order = orders.get_order(xconn, "ORD-1")
    assert order["status"] == "confirmed"  # draft confirmed by allocation
    assert order["lines"][0]["qty_reserved"] == 30  # type: ignore[index]

    dispatched = crossdock.dispatch_flow(xconn, number=number, at=f"{FLOW_DAY}T10:00:00Z")
    assert dispatched["dispatched_now"] == 30
    assert dispatched["status"] == "staged"  # 10 units still in the lane
    assert orders.get_order(xconn, "ORD-1")["status"] == "picking"

    diverted = crossdock.divert_flow(xconn, number=number, location_code="FZ-A01")
    assert diverted["diverted_now"] == 10
    assert diverted["status"] == "dispatched"
    assert diverted["remaining_in_lane"] == 0
    stock = xconn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS qty FROM stock s "
        "JOIN locations loc ON loc.id = s.location_id WHERE loc.code = 'FZ-A01'"
    ).fetchone()
    assert int(stock["qty"]) == 10
    lane = crossdock.get_lane(xconn, "XD-LANE-1")
    assert lane["staged_units"] == 0


def test_stage_guards_and_capacity(xconn: sqlite3.Connection) -> None:
    flow = planned_flow(xconn, qty=60)
    number = str(flow["number"])
    with pytest.raises(ValidationError, match="nothing to stage"):
        crossdock.stage_flow(xconn, number=number)
    with pytest.raises(CapacityError):
        crossdock.stage_flow(xconn, number=number, qty=51)  # lane holds 50
    with pytest.raises(ConflictError, match="planned 60"):
        crossdock.stage_flow(xconn, number=number, qty=40, damaged_qty=21)
    staged = crossdock.stage_flow(xconn, number=number, qty=40)
    assert staged["staged_qty"] == 40
    with pytest.raises(ConflictError, match="planned 60"):
        crossdock.stage_flow(xconn, number=number, qty=21)
    with pytest.raises(StateError, match="still holds"):
        crossdock.set_lane_status(xconn, location_code="XD-LANE-1", status="maintenance")


def test_damaged_staging_holds_dispatch_until_resolved(
    xconn: sqlite3.Connection,
) -> None:
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    flow = planned_flow(xconn)
    number = str(flow["number"])
    staged = crossdock.stage_flow(
        xconn,
        number=number,
        qty=35,
        damaged_qty=5,
        quarantine_location_code="FZ-Q01",
        damage_reason="crushed cases",
    )
    assert staged["status"] == "exception"
    assert staged["exception_kind"] == "damaged"
    assert staged["damaged_qty"] == 5
    damaged_lot = xconn.execute("SELECT status FROM lots WHERE lot_code = 'LOT-1-DMG'").fetchone()
    assert damaged_lot["status"] == "quarantine"
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    with pytest.raises(StateError, match="exception hold"):
        crossdock.dispatch_flow(xconn, number=number)
    resolved = crossdock.resolve_exception(xconn, number=number, note="QA cleared")
    assert resolved["status"] == "staged"
    dispatched = crossdock.dispatch_flow(xconn, number=number)
    assert dispatched["dispatched_now"] == 10
    report = crossdock_reports.exceptions_report(xconn)
    assert report["open_exceptions"] == 0


def test_short_exception_does_not_block_dispatch(xconn: sqlite3.Connection) -> None:
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 25)])
    flow = planned_flow(xconn)
    number = str(flow["number"])
    crossdock.stage_flow(xconn, number=number, qty=25)
    receiving.complete_receipt(xconn, reference="RCV-1", short_close=True, note="15 short on truck")
    held = crossdock.report_exception(xconn, number=number, kind="short", note="truck 15 short")
    assert held["short_qty"] == 15
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    dispatched = crossdock.dispatch_flow(xconn, number=number)
    assert dispatched["status"] == "dispatched"  # receipt completed short
    assert dispatched["dispatched_qty"] == 25


def test_allocate_guards(xconn: sqlite3.Connection) -> None:
    flow = planned_flow(xconn)
    number = str(flow["number"])
    with pytest.raises(StateError, match="stage units"):
        crossdock.allocate_flow(xconn, number=number, order_reference="ORD-X")
    crossdock.stage_flow(xconn, number=number, qty=40)
    with pytest.raises(ValidationError, match="no target order"):
        crossdock.allocate_flow(xconn, number=number)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    with pytest.raises(ConflictError, match="short 10"):
        crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1", qty=11)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    with pytest.raises(ConflictError, match="already fully"):
        crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    with pytest.raises(StateError, match="only an unstaged"):
        crossdock.cancel_flow(xconn, number=number)


def test_divert_guards(xconn: sqlite3.Connection) -> None:
    flow = planned_flow(xconn)
    number = str(flow["number"])
    crossdock.stage_flow(xconn, number=number, qty=40)
    with pytest.raises(ValidationError, match="pallet, shelf, or bulk"):
        crossdock.divert_flow(xconn, number=number, location_code="FZ-Q01")
    with pytest.raises(ConflictError, match="unallocated"):
        crossdock.divert_flow(xconn, number=number, location_code="FZ-A01", qty=41)
    diverted = crossdock.divert_flow(xconn, number=number, location_code="FZ-A01", qty=15)
    assert diverted["status"] == "staged"
    assert diverted["remaining_in_lane"] == 25
    # Diverted units are FEFO-visible storage stock now.
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 15)])
    confirmed = orders.confirm_order(xconn, "ORD-1")
    assert confirmed["lines"][0]["qty_reserved"] == 15  # type: ignore[index]
    assert confirmed["lines"][0]["allocations"][0]["location_code"] == "FZ-A01"  # type: ignore[index]


def test_dwell_board_and_throughput(xconn: sqlite3.Connection) -> None:
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 40)])
    line_id = book_receipt(xconn)
    flow = crossdock.plan_flow(
        xconn,
        receipt_reference="RCV-1",
        line_id=line_id,
        lane_code="XD-LANE-1",
        order_reference="ORD-1",
    )
    number = str(flow["number"])
    crossdock.stage_flow(xconn, number=number, qty=40, at=f"{FLOW_DAY}T08:00:00Z")
    board = crossdock_reports.lane_board(xconn, as_of=f"{FLOW_DAY}T12:00:00Z")
    lane = board["lanes"][0]  # type: ignore[index]
    assert lane["oldest_dwell_minutes"] == 240
    assert lane["breaching_flows"] == 1  # SLA is 180
    assert board["breaching_flows"] == 1
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{FLOW_DAY}T09:00:00Z")
    assert dwell["flows"][0]["dwell_minutes"] == 60  # type: ignore[index]
    assert dwell["flows"][0]["sla_breached"] is False  # type: ignore[index]

    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    crossdock.dispatch_flow(xconn, number=number, at=f"{FLOW_DAY}T10:30:00Z")
    report = crossdock_reports.throughput_report(xconn, since=FLOW_DAY, until=FLOW_DAY)
    assert report["staged_units"] == 40
    assert report["dispatched_units"] == 40
    assert report["avg_dwell_minutes"] == 150
    assert report["sla_compliance_bp"] == 10000
    with pytest.raises(ValidationError, match="until"):
        crossdock_reports.throughput_report(xconn, since=FLOW_DAY, until="2020-01-01")


def test_list_and_get_flow(xconn: sqlite3.Connection) -> None:
    flow = planned_flow(xconn)
    number = str(flow["number"])
    assert [f["number"] for f in crossdock.list_flows(xconn)] == [number]
    assert crossdock.list_flows(xconn, status="staged") == []
    assert len(crossdock.list_flows(xconn, lane_code="XD-LANE-1")) == 1
    with pytest.raises(NotFoundError):
        crossdock.get_flow(xconn, "XD-1999-9999")
    with pytest.raises(ValidationError):
        crossdock.list_flows(xconn, limit=0)
