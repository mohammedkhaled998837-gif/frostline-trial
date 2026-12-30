"""Adversarial review round 13: incidents, onboarding, transport.

Each defect test was proven failing against the round-13 code before
the fix; the race guards pin behaviour that was already sound.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from frostline import catalog, incidents, incidents_reports, onboarding, transport
from frostline import db as db_module
from frostline.errors import FrostlineError, StateError, ValidationError
from frostline.timeutil import today_utc
from helpers import seed_customer, seed_order, seed_product

TODAY = today_utc()
YESTERDAY = TODAY - timedelta(days=1)
TOMORROW = TODAY + timedelta(days=1)


def ts(day: object, hour: int = 9) -> str:
    return f"{day}T{hour:02d}:00:00Z"


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    onboarding.create_template(
        conn,
        code="STANDARD",
        name="Standard",
        items=[
            {
                "item_code": "LICENCE",
                "label": "Trade licence",
                "kind": "licence",
                "required": True,
                "requires_expiry": True,
            }
        ],
        review_interval_days=365,
    )
    yield conn


def make_incident(conn: sqlite3.Connection) -> str:
    record = incidents.create_incident(
        conn,
        category="temperature",
        title="Freezer warmed",
        occurred_at=ts(YESTERDAY - timedelta(days=1)),
        reported_at=ts(YESTERDAY - timedelta(days=1), 10),
    )
    return str(record["number"])


def settled_incident(conn: sqlite3.Connection) -> str:
    number = make_incident(conn)
    incidents.record_root_cause(conn, number, root_cause="Door seal torn")
    action = incidents.add_action(
        conn,
        number,
        kind="corrective",
        description="Replace seal",
        owner="maintenance",
        due_date=TOMORROW.isoformat(),
    )
    incidents.complete_action(conn, int(action["id"]), completed_at=ts(YESTERDAY, 12))
    incidents.mark_awaiting_verification(conn, number)
    return number


def ready_case(conn: sqlite3.Connection, *, expires: str = "2027-06-01") -> str:
    case = onboarding.open_case(conn, customer_code="ACME", template_code="STANDARD")
    number = str(case["number"])
    onboarding.record_document(
        conn, number, "LICENCE", reference="LIC-1", issued_at="2026-01-01", expires_at=expires
    )
    onboarding.verify_document(conn, number, "LICENCE", on_date=TODAY.isoformat())
    onboarding.set_risk_rating(conn, number, risk_rating="low")
    onboarding.submit_case(conn, number)
    return number


def routed(conn: sqlite3.Connection, *, qty: int = 10) -> str:
    customer = seed_customer(conn, "BETA")
    product = seed_product(conn, customer, "PEAS")
    order_id = seed_order(conn, customer, "ORD-1")
    if qty:
        conn.execute(
            "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
            (order_id, product, qty),
        )
    conn.commit()
    route = transport.create_route(
        conn, route_date=YESTERDAY.isoformat(), vehicle_plate="TRL-1", driver_name="Sam"
    )
    number = str(route["number"])
    transport.add_stop(conn, route_number=number, order_reference="ORD-1")
    return number


# -- incidents ----------------------------------------------------------


def test_incident_empty_timestamps_are_not_silently_now(rconn: sqlite3.Connection) -> None:
    for bad in ("", "  ", 0, False):
        with pytest.raises(ValidationError):
            incidents.create_incident(
                rconn,
                category="safety",
                title="Near miss",
                occurred_at=bad,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            incidents.create_incident(
                rconn,
                category="safety",
                title="Near miss",
                reported_at=bad,  # type: ignore[arg-type]
            )
    number = make_incident(rconn)
    with pytest.raises(ValidationError):
        incidents.add_timeline_entry(rconn, number, body="note", entry_at="")
    action = incidents.add_action(
        rconn,
        number,
        kind="corrective",
        description="Fix",
        owner="ops",
        due_date=TOMORROW.isoformat(),
    )
    with pytest.raises(ValidationError):
        incidents.complete_action(rconn, int(action["id"]), completed_at="")
    settled = settled_incident(rconn)
    with pytest.raises(ValidationError):
        incidents.record_effectiveness(rconn, settled, result="pass", checked_at="")


def test_manual_timeline_cannot_forge_lifecycle_kinds(rconn: sqlite3.Connection) -> None:
    number = make_incident(rconn)
    for kind in ("status", "root_cause", "effectiveness", "action", "link", "containment"):
        with pytest.raises(ValidationError):
            incidents.add_timeline_entry(rconn, number, body="forged", kind=kind)
    record = incidents.add_timeline_entry(rconn, number, body="operator note")
    assert record["timeline"][-1]["kind"] == "note"  # type: ignore[index]


def test_terminal_incident_record_is_frozen(rconn: sqlite3.Connection) -> None:
    number = settled_incident(rconn)
    with pytest.raises(StateError):
        incidents.record_containment(rconn, number, containment="changed after the fact")
    # Yesterday afternoon, not today at nine: a fixed morning hour
    # today is still in the future when the suite runs before it.
    incidents.record_effectiveness(rconn, number, result="pass", checked_at=ts(YESTERDAY, 13))
    incidents.close_incident(rconn, number)
    with pytest.raises(StateError):
        incidents.link_references(rconn, number, claim_ref="CLM-9")
    # Late evidence notes stay allowed on the closed record.
    incidents.add_timeline_entry(rconn, number, body="late evidence")


def test_capa_timestamps_cannot_precede_the_incident(rconn: sqlite3.Connection) -> None:
    number = make_incident(rconn)
    incidents.record_root_cause(rconn, number, root_cause="Seal")
    action = incidents.add_action(
        rconn,
        number,
        kind="corrective",
        description="Fix",
        owner="ops",
        due_date=TOMORROW.isoformat(),
    )
    before = ts(YESTERDAY - timedelta(days=5))
    with pytest.raises(ValidationError):
        incidents.complete_action(rconn, int(action["id"]), completed_at=before)
    incidents.complete_action(rconn, int(action["id"]), completed_at=ts(YESTERDAY, 12))
    incidents.mark_awaiting_verification(rconn, number)
    # Effectiveness cannot be checked before the actions it judges finished.
    with pytest.raises(ValidationError):
        incidents.record_effectiveness(rconn, number, result="pass", checked_at=ts(YESTERDAY, 11))
    incidents.record_effectiveness(rconn, number, result="pass", checked_at=ts(YESTERDAY, 13))
    # Nor can a re-check rewind past the previous check.
    with pytest.raises(ValidationError):
        incidents.record_effectiveness(rconn, number, result="fail", checked_at=ts(YESTERDAY, 12))


def test_overdue_owner_filter_is_typed(rconn: sqlite3.Connection) -> None:
    for bad in (123, "", "  ", ["ops"]):
        with pytest.raises(ValidationError):
            incidents_reports.overdue_actions(rconn, owner=bad)  # type: ignore[arg-type]


# -- onboarding ---------------------------------------------------------


def test_approval_cannot_predate_the_paper(rconn: sqlite3.Connection) -> None:
    number = ready_case(rconn)
    with pytest.raises(StateError):
        onboarding.approve_case(rconn, number, on_date="2025-12-31")
    onboarding.approve_case(rconn, number, on_date=TODAY.isoformat())
    with pytest.raises(StateError):
        onboarding.complete_review(rconn, number, on_date="2025-12-31")
    onboarding.suspend_case(rconn, number, reason="audit")
    with pytest.raises(StateError):
        onboarding.reinstate_case(rconn, number, on_date="2025-12-31")


def test_next_review_lands_on_expiry_day_itself(rconn: sqlite3.Connection) -> None:
    number = ready_case(rconn, expires=TODAY.isoformat())
    case = onboarding.approve_case(rconn, number, on_date=TODAY.isoformat())
    assert case["next_review_at"] == TODAY.isoformat()


def test_record_document_empty_dates_are_not_silently_cleared(
    rconn: sqlite3.Connection,
) -> None:
    case = onboarding.open_case(rconn, customer_code="ACME", template_code="STANDARD")
    number = str(case["number"])
    for bad in ("", 0, False):
        with pytest.raises(ValidationError):
            onboarding.record_document(rconn, number, "LICENCE", issued_at=bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            onboarding.record_document(rconn, number, "LICENCE", expires_at=bad)  # type: ignore[arg-type]


def test_report_horizons_do_not_overflow_the_calendar(rconn: sqlite3.Connection) -> None:
    number = ready_case(rconn)
    onboarding.approve_case(rconn, number, on_date=TODAY.isoformat())
    expiry = onboarding.document_expiry_alerts(rconn, as_of="9999-12-31", within_days=3650)
    assert expiry["expired_count"] == 1
    reviews = onboarding.review_due_report(rconn, as_of="9999-12-31", within_days=3650)
    assert reviews["overdue_count"] == 1


def test_template_item_count_is_capped(rconn: sqlite3.Connection) -> None:
    items = [
        {"item_code": f"ITEM-{index}", "label": f"Item {index}", "kind": "other"}
        for index in range(101)
    ]
    with pytest.raises(ValidationError):
        onboarding.create_template(rconn, code="HUGE", name="Huge", items=items)


# -- transport ----------------------------------------------------------


def test_temp_checks_join_the_route_clock(rconn: sqlite3.Connection) -> None:
    number = routed(rconn)
    transport.record_temp_check(
        rconn, route_number=number, temp_milli=-20_000, at=ts(YESTERDAY, 10)
    )
    # Departure cannot precede a check already taken on the vehicle.
    with pytest.raises(ValidationError):
        transport.depart_route(rconn, route_number=number, at=ts(YESTERDAY, 9))
    transport.depart_route(rconn, route_number=number, at=ts(YESTERDAY, 11))
    transport.record_pod(
        rconn,
        route_number=number,
        sequence=1,
        received_qty=10,
        signature_name="Jo",
        at=ts(YESTERDAY, 12),
    )
    # A check cannot be backdated before the delivery it follows.
    with pytest.raises(ValidationError):
        transport.record_temp_check(
            rconn, route_number=number, temp_milli=-20_000, at=ts(YESTERDAY, 11)
        )


def test_pod_exception_kind_is_typed(rconn: sqlite3.Connection) -> None:
    number = routed(rconn)
    transport.depart_route(rconn, route_number=number, at=ts(YESTERDAY, 8))
    for bad in (123, ["short"], True):
        with pytest.raises(ValidationError):
            transport.record_pod(
                rconn,
                route_number=number,
                sequence=1,
                received_qty=0,
                exception_kind=bad,  # type: ignore[arg-type]
                at=ts(YESTERDAY, 9),
            )
    with pytest.raises(ValidationError):
        transport.fail_stop(
            rconn, route_number=number, sequence=1, exception_kind="", at=ts(YESTERDAY, 9)
        )


def test_zero_quantity_order_cannot_be_routed(rconn: sqlite3.Connection) -> None:
    customer = seed_customer(rconn, "BETA")
    seed_order(rconn, customer, "ORD-EMPTY")
    route = transport.create_route(
        rconn, route_date=YESTERDAY.isoformat(), vehicle_plate="TRL-1", driver_name="Sam"
    )
    with pytest.raises(StateError):
        transport.add_stop(rconn, route_number=str(route["number"]), order_reference="ORD-EMPTY")


# -- races already sound -------------------------------------------------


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


def test_double_close_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "close.db")
    conn = db_module.connect(path)
    try:
        number = settled_incident(conn)
        incidents.record_effectiveness(conn, number, result="pass", checked_at=ts(YESTERDAY, 13))
    finally:
        conn.close()
    results = _race(path, lambda c: incidents.close_incident(c, number))
    assert results == ["StateError", "ok"]


def test_double_approve_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "approve.db")
    conn = db_module.connect(path)
    try:
        catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
        onboarding.create_template(
            conn,
            code="STANDARD",
            name="Standard",
            items=[
                {
                    "item_code": "LICENCE",
                    "label": "Trade licence",
                    "kind": "licence",
                    "required": True,
                    "requires_expiry": True,
                }
            ],
        )
        number = ready_case(conn)
    finally:
        conn.close()
    results = _race(path, lambda c: onboarding.approve_case(c, number, on_date=TODAY.isoformat()))
    assert results == ["StateError", "ok"]


def test_double_pod_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "pod.db")
    conn = db_module.connect(path)
    try:
        number = routed(conn)
        transport.depart_route(conn, route_number=number, at=ts(YESTERDAY, 8))
    finally:
        conn.close()
    results = _race(
        path,
        lambda c: transport.record_pod(
            c,
            route_number=number,
            sequence=1,
            received_qty=10,
            signature_name="Jo",
            at=ts(YESTERDAY, 9),
        ),
    )
    assert results == ["StateError", "ok"]
