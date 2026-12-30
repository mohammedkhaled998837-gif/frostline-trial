"""Service tests for delivery routes, stops, POD, and reports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import transport
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.timeutil import today_utc
from frostline.transport_schema import apply_transport_schema
from helpers import seed_customer, seed_order, seed_product

DAY = (today_utc() - timedelta(days=1)).isoformat()


def at(hour: int, minute: int = 0) -> str:
    return f"{DAY}T{hour:02d}:{minute:02d}:00Z"


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_transport_schema(conn)
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    peas = seed_product(conn, acme, "PEAS")
    corn = seed_product(conn, beta, "CORN")
    for customer, product, reference, qty in (
        (acme, peas, "ORD-1", 40),
        (beta, corn, "ORD-2", 25),
        (acme, peas, "ORD-3", 10),
    ):
        order_id = seed_order(conn, customer, reference)
        conn.execute(
            "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
            (order_id, product, qty),
        )
    conn.commit()
    yield conn


def make_route(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    return transport.create_route(
        conn,
        route_date=DAY,
        vehicle_plate="TRL-441",
        driver_name="Sam Reyes",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        **kwargs,  # type: ignore[arg-type]
    )  # type: ignore[return-value]


def routed(conn: sqlite3.Connection) -> str:
    number = str(make_route(conn)["number"])
    transport.add_stop(conn, route_number=number, order_reference="ORD-1", planned_at=at(9))
    transport.add_stop(conn, route_number=number, order_reference="ORD-2", planned_at=at(10))
    return number


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("transport_temp_checks", "transport_stops", "transport_routes"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        transport.list_routes(conn)
    apply_transport_schema(conn)
    apply_transport_schema(conn)  # idempotent
    assert transport.list_routes(conn) == []
    conn.execute("DROP TABLE transport_stops")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_transport_schema(conn)


def test_route_lifecycle_and_pod(tconn: sqlite3.Connection) -> None:
    number = routed(tconn)
    route = transport.get_route(tconn, number)
    assert route["status"] == "planned"
    assert route["stop_count"] == 2
    assert route["expected_qty"] == 65
    assert [s["sequence"] for s in route["stops"]] == [1, 2]  # type: ignore[index]

    transport.depart_route(tconn, route_number=number, at=at(8))
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(9, 10))
    route = transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=40,
        signature_name="Jo Lee",
        at=at(9, 20),
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "delivered"
    assert stop["short_qty"] == 0

    route = transport.record_pod(
        tconn,
        route_number=number,
        sequence=2,
        received_qty=20,
        signature_name="Pat Kim",
        exception_kind="damaged",
        exception_note="5 crushed cases",
        at=at(10, 5),
    )
    assert route["received_qty"] == 60
    route = transport.complete_route(
        tconn,
        route_number=number,
        at=at(11),
        fuel_cents=8500,
        tolls_cents=1200,
        driver_cents=22000,
    )
    assert route["status"] == "completed"
    assert route["total_cost_cents"] == 31700
    # POD never mutated the orders themselves.
    statuses = {
        row["reference"]: row["status"]
        for row in tconn.execute("SELECT reference, status FROM orders")
    }
    assert statuses["ORD-1"] == "confirmed"
    assert statuses["ORD-2"] == "confirmed"


def test_stop_planning_guards(tconn: sqlite3.Connection) -> None:
    number = routed(tconn)
    with pytest.raises(ConflictError, match="already on open route"):
        transport.add_stop(tconn, route_number=number, order_reference="ORD-1")
    other = str(make_route(tconn)["number"])
    with pytest.raises(ConflictError, match="already on open route"):
        transport.add_stop(tconn, route_number=other, order_reference="ORD-2")
    with pytest.raises(NotFoundError):
        transport.add_stop(tconn, route_number=other, order_reference="ORD-99")
    draft = seed_order(tconn, 1, "ORD-DRAFT", status="draft")
    assert draft > 0
    with pytest.raises(StateError, match="draft"):
        transport.add_stop(tconn, route_number=other, order_reference="ORD-DRAFT")
    with pytest.raises(ConflictError, match="sequence 1"):
        transport.add_stop(tconn, route_number=number, order_reference="ORD-3", sequence=1)
    route = transport.remove_stop(tconn, route_number=number, sequence=2)
    assert route["stop_count"] == 1
    # The freed order can join the other route now.
    transport.add_stop(tconn, route_number=other, order_reference="ORD-2")
    transport.depart_route(tconn, route_number=number, at=at(8))
    with pytest.raises(StateError, match="planned"):
        transport.add_stop(tconn, route_number=number, order_reference="ORD-3")


def test_pod_rules(tconn: sqlite3.Connection) -> None:
    number = routed(tconn)
    with pytest.raises(StateError, match="in-progress"):
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=1,
            received_qty=40,
            signature_name="Jo",
            at=at(9),
        )
    transport.depart_route(tconn, route_number=number, at=at(8))
    with pytest.raises(ValidationError, match="exceeds"):
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=1,
            received_qty=41,
            signature_name="Jo",
            at=at(9),
        )
    with pytest.raises(ValidationError, match="signature"):
        transport.record_pod(tconn, route_number=number, sequence=1, received_qty=40, at=at(9))
    with pytest.raises(ValidationError, match="exception"):
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=1,
            received_qty=39,
            signature_name="Jo",
            at=at(9),
        )
    with pytest.raises(ValidationError, match="precedes"):
        transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(7))
    route = transport.fail_stop(
        tconn,
        route_number=number,
        sequence=1,
        exception_kind="refused",
        exception_note="gate closed",
        at=at(9, 30),
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "failed"
    assert stop["received_qty"] == 0
    assert stop["short_qty"] == 40
    with pytest.raises(StateError, match="open stops"):
        transport.complete_route(tconn, route_number=number, at=at(11))


def test_cancel_frees_orders_and_empty_route_cannot_depart(
    tconn: sqlite3.Connection,
) -> None:
    empty = str(make_route(tconn)["number"])
    with pytest.raises(StateError, match="no stops"):
        transport.depart_route(tconn, route_number=empty, at=at(8))
    transport.cancel_route(tconn, route_number=empty, reason="vehicle down")
    with pytest.raises(StateError, match="cancelled"):
        transport.set_costs(tconn, route_number=empty, fuel_cents=100)

    number = routed(tconn)
    transport.cancel_route(tconn, route_number=number, reason="snow")
    again = str(make_route(tconn)["number"])
    route = transport.add_stop(tconn, route_number=again, order_reference="ORD-1")
    assert route["stop_count"] == 1


def test_cost_and_on_time_reports(tconn: sqlite3.Connection) -> None:
    number = routed(tconn)
    transport.depart_route(tconn, route_number=number, at=at(8))
    transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=40,
        signature_name="Jo",
        at=at(9, 10),
    )
    transport.record_pod(
        tconn,
        route_number=number,
        sequence=2,
        received_qty=25,
        signature_name="Pat",
        at=at(10, 40),
    )
    transport.complete_route(
        tconn,
        route_number=number,
        at=at(11, 30),
        fuel_cents=9000,
        tolls_cents=1000,
        driver_cents=20000,
    )
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["total_cost_cents"] == 30000
    assert cost["cost_per_stop_cents"] == 15000
    assert cost["cost_per_delivered_order_cents"] == 15000
    assert cost["cost_per_received_unit_cents"] == 462  # 30000/65 half-up

    on_time = transport.on_time_report(tconn, since=DAY, until=DAY, grace_minutes=15)
    assert on_time["judged_stops"] == 2
    assert on_time["on_time_stops"] == 1
    assert on_time["late_stops"] == 1
    assert on_time["on_time_bp"] == 5000
    assert on_time["worst"]["order_reference"] == "ORD-2"  # type: ignore[index]


def test_exceptions_and_temp_reports(tconn: sqlite3.Connection) -> None:
    number = routed(tconn)
    transport.depart_route(tconn, route_number=number, at=at(8))
    report = transport.record_temp_check(
        tconn, route_number=number, temp_milli=-21_500, at=at(8, 30)
    )
    assert report["excursion_count"] == 0
    report = transport.record_temp_check(
        tconn,
        route_number=number,
        temp_milli=-15_000,
        at=at(9, 30),
        note="door open at stop 1",
    )
    assert report["check_count"] == 2
    assert report["excursion_count"] == 1
    assert report["max_temp_milli"] == -15_000

    transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=38,
        signature_name="Jo",
        exception_kind="short",
        at=at(9, 40),
    )
    transport.fail_stop(
        tconn, route_number=number, sequence=2, exception_kind="refused", at=at(10, 30)
    )
    exceptions = transport.exceptions_report(tconn, since=DAY, until=DAY)
    assert exceptions["exception_stops"] == 2
    by_kind = {row["kind"]: row for row in exceptions["by_kind"]}  # type: ignore[index]
    assert by_kind["short"]["short_qty"] == 2
    assert by_kind["refused"]["short_qty"] == 25


def test_create_validation(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        transport.create_route(
            tconn, route_date="27-12-2026", vehicle_plate="TRL-1", driver_name="Sam"
        )
    with pytest.raises(ValidationError, match="above maximum"):
        transport.create_route(
            tconn,
            route_date=DAY,
            vehicle_plate="TRL-1",
            driver_name="Sam",
            temp_min_milli=-10_000,
            temp_max_milli=-20_000,
        )
    with pytest.raises(ValidationError):
        transport.create_route(tconn, route_date=DAY, vehicle_plate="TRL-1", driver_name="  ")
    number = routed(tconn)
    with pytest.raises(ValidationError, match="negative"):
        transport.set_costs(tconn, route_number=number, fuel_cents=-1)
    with pytest.raises(NotFoundError):
        transport.get_route(tconn, "RTE-2026-9999")
    routes = transport.list_routes(tconn, status="planned", since=DAY, until=DAY)
    assert [route["number"] for route in routes] == [number]
