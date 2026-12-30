"""Deep boundary tests for cross-dock operations (round 13).

Pins lane SLA breach edges (exactly at SLA, one minute over, dwell
flooring), divert/dispatch count reconciliation across partial
operations, throughput compliance edges, and lane utilization.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import crossdock, crossdock_reports, orders, receiving
from frostline.crossdock_schema import apply_crossdock_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import today_utc
from helpers import seed_chamber, seed_customer, seed_location, seed_product

EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
# Stage and dispatch yesterday so explicit clock times are never
# in the future whatever time the suite runs.
YESTERDAY = (today_utc() - timedelta(days=1)).isoformat()


@pytest.fixture()
def xconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_crossdock_schema(conn)
    chamber = seed_chamber(conn, "FZ1")
    seed_location(conn, chamber, "FZ-A01", kind="pallet", capacity_units=500)
    seed_location(conn, chamber, "FZ-Q01", kind="quarantine", capacity_units=50)
    seed_location(conn, chamber, "XD-LANE-1", kind="dock", capacity_units=50)
    seed_location(conn, chamber, "XD-LANE-2", kind="dock", capacity_units=0)
    acme = seed_customer(conn, "ACME")
    seed_product(conn, acme, "PEAS")
    crossdock.create_lane(conn, location_code="XD-LANE-1", dwell_sla_minutes=180)
    crossdock.create_lane(conn, location_code="XD-LANE-2")
    yield conn


def staged_flow(
    conn: sqlite3.Connection,
    *,
    qty: int = 40,
    reference: str = "RCV-1",
    lot: str = "LOT-1",
    lane: str = "XD-LANE-1",
    at: str | None = None,
    order_qty: int | None = None,
) -> str:
    receipt = receiving.create_receipt(
        conn,
        reference=reference,
        customer_code="ACME",
        lines=(ReceiptLineInput(sku="PEAS", lot_code=lot, expected_qty=qty, expiry_date=EXPIRY),),
    )
    line_id = int(receipt["lines"][0]["id"])  # type: ignore[index]
    receiving.arrive_receipt(conn, reference=reference)
    receiving.start_receiving(conn, reference=reference)
    order_reference = None
    if order_qty is not None:
        order_reference = f"ORD-{reference}"
        orders.create_order(
            conn, customer_code="ACME", reference=order_reference, lines=[("PEAS", order_qty)]
        )
    flow = crossdock.plan_flow(
        conn,
        receipt_reference=reference,
        line_id=line_id,
        lane_code=lane,
        order_reference=order_reference,
    )
    number = str(flow["number"])
    crossdock.stage_flow(conn, number=number, qty=qty, at=at or f"{YESTERDAY}T08:00:00Z")
    return number


def board_lane(conn: sqlite3.Connection, as_of: str, code: str = "XD-LANE-1") -> dict:
    board = crossdock_reports.lane_board(conn, as_of=as_of)
    return {lane["location_code"]: lane for lane in board["lanes"]}[code]


# -- SLA breach edges ---------------------------------------------------


def test_dwell_exactly_at_sla_does_not_breach(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn)
    lane = board_lane(xconn, f"{YESTERDAY}T11:00:00Z")  # 180 minutes, SLA 180
    assert lane["oldest_dwell_minutes"] == 180
    assert lane["breaching_flows"] == 0
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T11:00:00Z")
    assert dwell["flows"][0]["sla_breached"] is False  # type: ignore[index]
    assert dwell["breaching_flows"] == 0


def test_dwell_one_minute_over_sla_breaches(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn)
    lane = board_lane(xconn, f"{YESTERDAY}T11:01:00Z")
    assert lane["oldest_dwell_minutes"] == 181
    assert lane["breaching_flows"] == 1


def test_dwell_floors_partial_minutes(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn, at=f"{YESTERDAY}T08:00:30Z")
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T08:01:29Z")
    assert dwell["flows"][0]["dwell_minutes"] == 0  # type: ignore[index]
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T08:01:30Z")
    assert dwell["flows"][0]["dwell_minutes"] == 1  # type: ignore[index]
    # As-of before staging clamps to zero rather than going negative.
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T07:00:00Z")
    assert dwell["flows"][0]["dwell_minutes"] == 0  # type: ignore[index]
    assert dwell["flows"][0]["sla_breached"] is False  # type: ignore[index]


def test_partial_dispatch_dwell_keeps_growing(xconn: sqlite3.Connection) -> None:
    # Dispatching part of a flow must not freeze its dwell clock:
    # the units still in the lane keep ageing toward the SLA.
    number = staged_flow(xconn, order_qty=10)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T09:00:00Z")
    lane = board_lane(xconn, f"{YESTERDAY}T20:00:00Z")
    assert lane["oldest_dwell_minutes"] == 720
    assert lane["breaching_flows"] == 1
    assert lane["staged_units"] == 30


def test_dispatched_flow_leaves_board_and_dwell(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, order_qty=40)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T09:00:00Z")
    lane = board_lane(xconn, f"{YESTERDAY}T20:00:00Z")
    assert lane["staged_units"] == 0
    assert lane["oldest_dwell_minutes"] is None
    assert lane["breaching_flows"] == 0
    assert crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T20:00:00Z")["flows"] == []
    flow = crossdock.get_flow(xconn, number)
    assert flow["dwell_minutes"] == 60  # final staged-to-dispatched
    assert flow["sla_breached"] is False


def test_dwell_report_breaching_first_then_longest(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn, qty=10, reference="RCV-A", lot="LOT-A", at=f"{YESTERDAY}T06:00:00Z")
    staged_flow(xconn, qty=10, reference="RCV-B", lot="LOT-B", at=f"{YESTERDAY}T07:00:00Z")
    staged_flow(xconn, qty=10, reference="RCV-C", lot="LOT-C", at=f"{YESTERDAY}T10:30:00Z")
    dwell = crossdock_reports.dwell_report(xconn, as_of=f"{YESTERDAY}T11:00:00Z")
    # A: 300 (breach), B: 240 (breach), C: 30 (within SLA).
    assert [f["dwell_minutes"] for f in dwell["flows"]] == [300, 240, 30]  # type: ignore[union-attr]
    assert dwell["breaching_flows"] == 2


# -- lane utilization ----------------------------------------------------


def test_lane_utilization_edges(xconn: sqlite3.Connection) -> None:
    lane = crossdock.get_lane(xconn, "XD-LANE-2")
    assert lane["capacity_units"] == 0
    assert lane["utilization_bp"] is None  # unbounded lane, not 0%
    staged_flow(xconn, qty=25)
    lane = crossdock.get_lane(xconn, "XD-LANE-1")
    assert lane["staged_units"] == 25
    assert lane["utilization_bp"] == 5_000
    assert lane["open_flows"] == 1
    staged_flow(xconn, qty=25, reference="RCV-2", lot="LOT-2")
    lane = crossdock.get_lane(xconn, "XD-LANE-1")
    assert lane["utilization_bp"] == 10_000  # exactly full
    assert lane["open_flows"] == 2


def test_lane_sla_bounds(xconn: sqlite3.Connection) -> None:
    chamber_row = xconn.execute("SELECT id FROM chambers WHERE code = 'FZ1'").fetchone()
    seed_location(xconn, int(chamber_row["id"]), "XD-LANE-3", kind="dock", capacity_units=10)
    lane = crossdock.create_lane(xconn, location_code="XD-LANE-3", dwell_sla_minutes=1)
    assert lane["dwell_sla_minutes"] == 1
    seed_location(xconn, int(chamber_row["id"]), "XD-LANE-4", kind="dock", capacity_units=10)
    with pytest.raises(ValidationError):
        crossdock.create_lane(xconn, location_code="XD-LANE-4", dwell_sla_minutes=-5)
    with pytest.raises(ValidationError):
        crossdock.create_lane(xconn, location_code="XD-LANE-4", dwell_sla_minutes=True)  # type: ignore[arg-type]


# -- divert / dispatch count reconciliation -----------------------------


def test_partial_dispatch_then_divert_counts(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, order_qty=15)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    dispatched = crossdock.dispatch_flow(xconn, number=number, qty=6, at=f"{YESTERDAY}T09:00:00Z")
    assert dispatched["dispatched_now"] == 6
    assert dispatched["dispatched_qty"] == 6
    assert dispatched["reserved_not_dispatched"] == 9
    assert dispatched["available_to_allocate"] == 25
    assert dispatched["remaining_in_lane"] == 34
    assert dispatched["status"] == "staged"
    with pytest.raises(ConflictError, match="reserved"):
        crossdock.dispatch_flow(xconn, number=number, qty=10)
    # Reserved units cannot be diverted from under the order.
    with pytest.raises(ConflictError, match="unallocated"):
        crossdock.divert_flow(xconn, number=number, location_code="FZ-A01", qty=26)
    diverted = crossdock.divert_flow(xconn, number=number, location_code="FZ-A01", qty=25)
    assert diverted["diverted_now"] == 25
    assert diverted["remaining_in_lane"] == 9
    assert diverted["available_to_allocate"] == 0
    final = crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T10:00:00Z")
    assert final["dispatched_now"] == 9
    assert final["status"] == "dispatched"
    assert final["remaining_in_lane"] == 0
    assert final["dispatched_qty"] + final["diverted_qty"] == final["staged_qty"]


def test_divert_everything_closes_as_diverted(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn)
    diverted = crossdock.divert_flow(xconn, number=number, location_code="FZ-A01")
    assert diverted["diverted_now"] == 40
    assert diverted["status"] == "diverted"
    assert diverted["remaining_in_lane"] == 0
    with pytest.raises(StateError, match="cannot divert"):
        crossdock.divert_flow(xconn, number=number, location_code="FZ-A01")
    with pytest.raises(StateError, match="cannot dispatch"):
        crossdock.dispatch_flow(xconn, number=number)
    lane = crossdock.get_lane(xconn, "XD-LANE-1")
    assert lane["staged_units"] == 0
    assert lane["open_flows"] == 0


def test_dispatch_before_staging_time_refused(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, order_qty=10, at=f"{YESTERDAY}T08:00:00Z")
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    with pytest.raises(ValidationError, match="before the staging"):
        crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T07:59:59Z")
    dispatched = crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T08:00:00Z")
    assert dispatched["dispatched_now"] == 10
    # Thirty units remain, so the dwell clock is still running.
    assert dispatched["remaining_in_lane"] == 30
    assert dispatched["sla_breached"] is True


def test_allocate_exact_available_then_no_more(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=20)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 50)])
    allocated = crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1", qty=20)
    assert allocated["allocated_now"] == 20
    assert allocated["available_to_allocate"] == 0
    with pytest.raises(StateError, match="no unallocated"):
        crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1", qty=1)
    with pytest.raises(StateError, match="no unallocated"):
        crossdock.divert_flow(xconn, number=number, location_code="FZ-A01")


def test_two_orders_share_one_flow(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=40)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 15)])
    orders.create_order(xconn, customer_code="ACME", reference="ORD-2", lines=[("PEAS", 25)])
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-1")
    allocated = crossdock.allocate_flow(xconn, number=number, order_reference="ORD-2")
    assert allocated["allocated_now"] == 25
    assert allocated["available_to_allocate"] == 0
    dispatched = crossdock.dispatch_flow(xconn, number=number, qty=20, at=f"{YESTERDAY}T09:00:00Z")
    assert dispatched["dispatched_now"] == 20
    # First link picked in full, second link picked partially.
    links = dispatched["allocations"]
    assert links[0]["allocation_status"] == "picked"  # type: ignore[index]
    assert links[1]["allocation_status"] == "reserved"  # type: ignore[index]
    final = crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T09:30:00Z")
    assert final["status"] == "dispatched"
    assert orders.get_order(xconn, "ORD-1")["status"] == "picking"
    assert orders.get_order(xconn, "ORD-2")["status"] == "picking"


# -- throughput compliance edges ----------------------------------------


def test_throughput_sla_compliance_boundary(xconn: sqlite3.Connection) -> None:
    # Dwell exactly at the 180-minute SLA is compliant.
    number = staged_flow(xconn, qty=10, order_qty=10)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T11:00:00Z")
    report = crossdock_reports.throughput_report(xconn, since=YESTERDAY, until=YESTERDAY)
    assert report["dispatched_flows"] == 1
    assert report["avg_dwell_minutes"] == 180
    assert report["sla_compliance_bp"] == 10_000


def test_throughput_one_minute_over_is_noncompliant(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=10, order_qty=10)
    crossdock.allocate_flow(xconn, number=number, order_reference="ORD-RCV-1")
    crossdock.dispatch_flow(xconn, number=number, at=f"{YESTERDAY}T11:01:00Z")
    report = crossdock_reports.throughput_report(xconn, since=YESTERDAY, until=YESTERDAY)
    assert report["sla_compliance_bp"] == 0
    assert report["avg_dwell_minutes"] == 181


def test_throughput_empty_window_is_none_not_perfect(xconn: sqlite3.Connection) -> None:
    staged_flow(xconn, qty=10)
    report = crossdock_reports.throughput_report(xconn, since=YESTERDAY, until=YESTERDAY)
    assert report["staged_units"] == 10
    assert report["dispatched_units"] == 0
    assert report["dispatched_flows"] == 0
    assert report["avg_dwell_minutes"] is None
    assert report["sla_compliance_bp"] is None
    day_before = (today_utc() - timedelta(days=2)).isoformat()
    report = crossdock_reports.throughput_report(xconn, since=day_before, until=day_before)
    assert report["staged_units"] == 0


def test_throughput_counts_diverted_and_damaged(xconn: sqlite3.Connection) -> None:
    number = staged_flow(xconn, qty=40)
    crossdock.divert_flow(xconn, number=number, location_code="FZ-A01", qty=15)
    report = crossdock_reports.throughput_report(xconn, since=YESTERDAY, until=YESTERDAY)
    assert report["staged_units"] == 40
    assert report["diverted_units"] == 15
    assert report["damaged_units"] == 0
    assert report["exception_flows"] == 0


def test_throughput_mixed_compliance_bp_floors(xconn: sqlite3.Connection) -> None:
    for index, dispatch_at in enumerate(
        [f"{YESTERDAY}T09:00:00Z", f"{YESTERDAY}T09:30:00Z", f"{YESTERDAY}T15:00:00Z"]
    ):
        number = staged_flow(
            xconn, qty=10, reference=f"RCV-{index}", lot=f"LOT-{index}", order_qty=10
        )
        crossdock.allocate_flow(xconn, number=number, order_reference=f"ORD-RCV-{index}")
        crossdock.dispatch_flow(xconn, number=number, at=dispatch_at)
    report = crossdock_reports.throughput_report(xconn, since=YESTERDAY, until=YESTERDAY)
    assert report["dispatched_flows"] == 3
    assert report["dispatched_units"] == 30
    assert report["sla_compliance_bp"] == 2 * 10_000 // 3
    assert report["avg_dwell_minutes"] == (60 + 90 + 420) // 3


# -- seeded invariant ----------------------------------------------------


def test_seeded_flow_counts_reconcile(xconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    number = staged_flow(xconn, qty=50)
    orders.create_order(xconn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 50)])
    allocated = dispatched = diverted = 0
    for _step in range(30):
        flow = crossdock.get_flow(xconn, number)
        if flow["status"] not in ("staged", "exception"):
            break
        action = rng.choice(["allocate", "dispatch", "divert"])
        try:
            if action == "allocate" and flow["available_to_allocate"] > 0:
                qty = rng.randint(1, int(flow["available_to_allocate"]))
                result = crossdock.allocate_flow(
                    xconn, number=number, order_reference="ORD-1", qty=qty
                )
                allocated += int(result["allocated_now"])
            elif action == "dispatch" and flow["reserved_not_dispatched"] > 0:
                qty = rng.randint(1, int(flow["reserved_not_dispatched"]))
                result = crossdock.dispatch_flow(
                    xconn, number=number, qty=qty, at=f"{YESTERDAY}T09:00:00Z"
                )
                dispatched += int(result["dispatched_now"])
            elif action == "divert" and flow["available_to_allocate"] > 0:
                qty = rng.randint(1, int(flow["available_to_allocate"]))
                result = crossdock.divert_flow(
                    xconn, number=number, location_code="FZ-A01", qty=qty
                )
                diverted += int(result["diverted_now"])
        except (ConflictError, StateError):
            continue
        flow = crossdock.get_flow(xconn, number)
        assert flow["allocated_qty"] == allocated
        assert flow["dispatched_qty"] == dispatched
        assert flow["diverted_qty"] == diverted
        assert flow["remaining_in_lane"] == 50 - dispatched - diverted
        assert flow["available_to_allocate"] == 50 - allocated - diverted
        assert flow["reserved_not_dispatched"] == allocated - dispatched
        lane = crossdock.get_lane(xconn, "XD-LANE-1")
        expected_units = flow["remaining_in_lane"] if flow["status"] == "staged" else 0
        assert lane["staged_units"] == expected_units
