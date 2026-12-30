"""Deep boundary tests for POD quantities, on-time grace, cost rounding."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import transport
from frostline.errors import StateError, ValidationError
from frostline.timeutil import today_utc
from frostline.transport_schema import apply_transport_schema
from helpers import seed_customer, seed_order, seed_product

DAY = (today_utc() - timedelta(days=1)).isoformat()


def at(hour: int, minute: int = 0, second: int = 0) -> str:
    return f"{DAY}T{hour:02d}:{minute:02d}:{second:02d}Z"


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_transport_schema(conn)
    acme = seed_customer(conn, "ACME")
    peas = seed_product(conn, acme, "PEAS")
    for reference, qty in (("ORD-1", 40), ("ORD-2", 25), ("ORD-3", 10), ("ORD-EMPTY", 0)):
        order_id = seed_order(conn, acme, reference)
        if qty:
            conn.execute(
                "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
                (order_id, peas, qty),
            )
    conn.commit()
    yield conn


def route_with(
    conn: sqlite3.Connection,
    stops: list[tuple[str, str | None]],
    **kwargs: object,
) -> str:
    defaults: dict[str, object] = {
        "route_date": DAY,
        "vehicle_plate": "TRL-441",
        "driver_name": "Sam Reyes",
        "temp_min_milli": -25_000,
        "temp_max_milli": -18_000,
    }
    defaults.update(kwargs)
    number = str(transport.create_route(conn, **defaults)["number"])  # type: ignore[arg-type]
    for reference, planned in stops:
        transport.add_stop(conn, route_number=number, order_reference=reference, planned_at=planned)
    return number


def departed(conn: sqlite3.Connection, number: str) -> None:
    transport.depart_route(conn, route_number=number, at=at(8))


def test_pod_exact_expected_is_full_delivery(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    route = transport.record_pod(
        tconn, route_number=number, sequence=1, received_qty=10, signature_name="Jo", at=at(9)
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "delivered"
    assert stop["short_qty"] == 0
    assert stop["exception_kind"] == ""


def test_pod_one_short_needs_exception_and_counts_short(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    with pytest.raises(ValidationError, match="exception"):
        transport.record_pod(
            tconn, route_number=number, sequence=1, received_qty=9, signature_name="Jo", at=at(9)
        )
    route = transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=9,
        signature_name="Jo",
        exception_kind="short",
        at=at(9),
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "delivered"
    assert stop["short_qty"] == 1


def test_pod_zero_received_is_failed_even_with_signature(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    route = transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=0,
        signature_name="Jo",
        exception_kind="refused",
        at=at(9),
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "failed"
    assert stop["short_qty"] == 10
    assert route["delivered_stops"] == 0
    assert route["failed_stops"] == 1


def test_zero_expected_order_cannot_be_routed(tconn: sqlite3.Connection) -> None:
    with pytest.raises(StateError, match="no units"):
        route_with(tconn, [("ORD-EMPTY", at(9))])


def test_pod_full_delivery_may_carry_late_exception(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    route = transport.record_pod(
        tconn,
        route_number=number,
        sequence=1,
        received_qty=10,
        signature_name="Jo",
        exception_kind="LATE",
        at=at(10),
    )
    stop = route["stops"][0]  # type: ignore[index]
    assert stop["status"] == "delivered"
    assert stop["exception_kind"] == "late"


def test_pod_hostile_quantities_typed(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    for bad in (-1, True, 10_000_001):
        with pytest.raises(ValidationError):
            transport.record_pod(
                tconn,
                route_number=number,
                sequence=1,
                received_qty=bad,  # type: ignore[arg-type]
                signature_name="Jo",
                at=at(9),
            )
    with pytest.raises(ValidationError, match="exception kind"):
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=1,
            received_qty=10,
            signature_name="Jo",
            exception_kind="stolen",
            at=at(9),
        )


def test_pod_twice_and_arrive_after_close_refused(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-3", at(9))])
    departed(tconn, number)
    transport.record_pod(
        tconn, route_number=number, sequence=1, received_qty=10, signature_name="Jo", at=at(9)
    )
    with pytest.raises(StateError, match="delivered"):
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=1,
            received_qty=10,
            signature_name="Jo",
            at=at(9, 5),
        )
    with pytest.raises(StateError, match="delivered"):
        transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(9, 6))


def test_route_clock_equal_moments_allowed_backwards_refused(
    tconn: sqlite3.Connection,
) -> None:
    number = route_with(tconn, [("ORD-1", at(9)), ("ORD-2", at(10))])
    departed(tconn, number)
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(8))
    transport.record_pod(
        tconn, route_number=number, sequence=1, received_qty=40, signature_name="Jo", at=at(8)
    )
    with pytest.raises(ValidationError, match="precedes"):
        transport.arrive_stop(tconn, route_number=number, sequence=2, at=at(7, 59, 59))
    transport.record_pod(
        tconn, route_number=number, sequence=2, received_qty=25, signature_name="Pat", at=at(8)
    )
    route = transport.complete_route(tconn, route_number=number, at=at(8))
    assert route["status"] == "completed"


def test_on_time_grace_boundary_whole_minutes(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9)), ("ORD-2", at(10)), ("ORD-3", at(11))])
    departed(tconn, number)
    # Exactly at grace, grace + 59 seconds (still 15 whole minutes), grace + 1 minute.
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(9, 15))
    transport.arrive_stop(tconn, route_number=number, sequence=2, at=at(10, 15, 59))
    transport.arrive_stop(tconn, route_number=number, sequence=3, at=at(11, 16))
    report = transport.on_time_report(tconn, since=DAY, until=DAY, grace_minutes=15)
    assert report["judged_stops"] == 3
    assert report["on_time_stops"] == 2
    assert report["late_stops"] == 1
    assert report["avg_lateness_minutes"] == 1
    assert report["worst"]["late_minutes"] == 16  # type: ignore[index]
    assert report["on_time_bp"] == 6666


def test_on_time_zero_grace_and_early_arrival(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9)), ("ORD-2", at(10))])
    departed(tconn, number)
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(8, 30))
    transport.arrive_stop(tconn, route_number=number, sequence=2, at=at(10, 0, 59))
    report = transport.on_time_report(tconn, since=DAY, until=DAY, grace_minutes=0)
    assert report["on_time_stops"] == 2
    assert report["late_stops"] == 0
    assert report["avg_lateness_minutes"] is None
    assert report["worst"] is None
    assert report["on_time_bp"] == 10000
    with pytest.raises(ValidationError):
        transport.on_time_report(tconn, grace_minutes=1441)
    with pytest.raises(ValidationError):
        transport.on_time_report(tconn, grace_minutes=-1)


def test_on_time_unplanned_and_pending_counted_separately(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", None), ("ORD-2", at(10)), ("ORD-3", at(11))])
    departed(tconn, number)
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(9))
    transport.arrive_stop(tconn, route_number=number, sequence=2, at=at(10))
    report = transport.on_time_report(tconn, since=DAY, until=DAY)
    assert report["judged_stops"] == 1
    assert report["unplanned_stops"] == 1
    assert report["pending_stops"] == 1
    empty = transport.on_time_report(tconn, since="2020-01-01", until="2020-01-01")
    assert empty["judged_stops"] == 0
    assert empty["on_time_bp"] is None


def test_on_time_worst_is_latest_not_first_late(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9)), ("ORD-2", at(10))])
    departed(tconn, number)
    transport.arrive_stop(tconn, route_number=number, sequence=1, at=at(9, 40))
    transport.arrive_stop(tconn, route_number=number, sequence=2, at=at(10, 20))
    report = transport.on_time_report(tconn, since=DAY, until=DAY, grace_minutes=15)
    assert report["worst"]["order_reference"] == "ORD-1"  # type: ignore[index]
    assert report["avg_lateness_minutes"] == (25 + 5) // 2


def test_cost_half_up_ties(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9)), ("ORD-2", at(10))])
    transport.set_costs(tconn, route_number=number, fuel_cents=5)
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["cost_per_stop_cents"] == 3  # 5/2 = 2.5 rounds up
    transport.set_costs(tconn, route_number=number, fuel_cents=1)
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["cost_per_stop_cents"] == 1  # 1/2 = 0.5 rounds up
    transport.set_costs(tconn, route_number=number, fuel_cents=3)
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["cost_per_stop_cents"] == 2  # 3/2 = 1.5 rounds up
    transport.set_costs(tconn, route_number=number, fuel_cents=4)
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["cost_per_stop_cents"] == 2  # exact


def test_cost_report_zero_divisors_are_none_not_zero(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))])
    transport.set_costs(tconn, route_number=number, fuel_cents=1000)
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["cost_per_stop_cents"] == 1000
    assert cost["cost_per_delivered_order_cents"] is None
    assert cost["cost_per_received_unit_cents"] is None
    empty = transport.cost_report(tconn, since="2020-01-01", until="2020-01-01")
    assert empty["route_count"] == 0
    assert empty["total_cost_cents"] == 0
    assert empty["cost_per_stop_cents"] is None


def test_cost_cap_boundary(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))])
    route = transport.set_costs(tconn, route_number=number, fuel_cents=100_000_000_00)
    assert route["total_cost_cents"] == 100_000_000_00
    with pytest.raises(ValidationError, match="implausibly large"):
        transport.set_costs(tconn, route_number=number, fuel_cents=100_000_000_01)
    with pytest.raises(ValidationError):
        transport.set_costs(tconn, route_number=number, fuel_cents=True)  # type: ignore[arg-type]


def test_costs_merge_partial_updates_keep_others(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))])
    transport.set_costs(tconn, route_number=number, fuel_cents=100, tolls_cents=20)
    route = transport.set_costs(tconn, route_number=number, driver_cents=300)
    assert route["total_cost_cents"] == 420
    route = transport.set_costs(tconn, route_number=number, fuel_cents=0)
    assert route["total_cost_cents"] == 320


def test_cancelled_route_excluded_from_reports(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))])
    transport.set_costs(tconn, route_number=number, fuel_cents=9999)
    transport.cancel_route(tconn, route_number=number, reason="snow")
    cost = transport.cost_report(tconn, since=DAY, until=DAY)
    assert cost["route_count"] == 0
    assert cost["total_cost_cents"] == 0


def test_temp_band_edges_are_in_band(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))])
    departed(tconn, number)
    for minute, temp in ((5, -25_000), (10, -18_000), (15, -25_001), (20, -17_999)):
        transport.record_temp_check(tconn, route_number=number, temp_milli=temp, at=at(8, minute))
    report = transport.temp_report(tconn, route_number=number)
    assert report["check_count"] == 4
    assert report["excursion_count"] == 2
    assert report["min_temp_milli"] == -25_001
    assert report["max_temp_milli"] == -17_999
    # Mean of the four readings, floored toward negative infinity.
    assert report["avg_temp_milli"] == (-25_000 - 18_000 - 25_001 - 17_999) // 4


def test_temp_report_no_band_never_excursion(tconn: sqlite3.Connection) -> None:
    number = route_with(tconn, [("ORD-1", at(9))], temp_min_milli=None, temp_max_milli=None)
    departed(tconn, number)
    transport.record_temp_check(tconn, route_number=number, temp_milli=30_000, at=at(8, 5))
    report = transport.temp_report(tconn, route_number=number)
    assert report["excursion_count"] == 0
    empty = transport.temp_report(tconn, since="2020-01-01", until="2020-01-01")
    assert empty["check_count"] == 0
    assert empty["avg_temp_milli"] is None


def test_seeded_pod_model_reconciles(tconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    acme_id = int(tconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    product_id = int(tconn.execute("SELECT id FROM products WHERE sku = 'PEAS'").fetchone()["id"])
    stops: list[tuple[str, str | None]] = []
    expected: dict[str, int] = {}
    for index in range(6):
        reference = f"ORD-S{index}"
        qty = rng.randint(1, 50)
        order_id = seed_order(tconn, acme_id, reference)
        tconn.execute(
            "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
            (order_id, product_id, qty),
        )
        stops.append((reference, at(9 + index)))
        expected[reference] = qty
    tconn.commit()
    number = route_with(tconn, stops)
    departed(tconn, number)
    received_total = 0
    delivered = 0
    for sequence, (reference, _) in enumerate(stops, start=1):
        qty = expected[reference]
        received = rng.randint(0, qty)
        received_total += received
        delivered += 1 if received > 0 else 0
        transport.record_pod(
            tconn,
            route_number=number,
            sequence=sequence,
            received_qty=received,
            signature_name="Jo" if received else None,
            exception_kind="short" if received < qty else None,
            at=at(9 + sequence),
        )
    route = transport.get_route(tconn, number)
    assert route["expected_qty"] == sum(expected.values())
    assert route["received_qty"] == received_total
    assert route["delivered_stops"] == delivered
    assert route["failed_stops"] == len(stops) - delivered
    exceptions = transport.exceptions_report(tconn, since=DAY, until=DAY)
    assert sum(int(row["short_qty"]) for row in exceptions["by_kind"]) == (  # type: ignore[index]
        sum(expected.values()) - received_total
    )
