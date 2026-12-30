"""Service tests for suppliers, purchase orders, and payables."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import purchasing
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.purchasing_schema import apply_purchasing_schema


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_purchasing_schema(conn)
    purchasing.create_supplier(
        conn, code="FILM-CO", name="Film Co", email="orders@film.example", payment_terms_days=45
    )
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    yield conn


def draft_order(conn: sqlite3.Connection) -> dict:
    return purchasing.create_purchase_order(
        conn,
        supplier_code="FILM-CO",
        lines=[
            {"item_code": "STRETCH-FILM", "qty": 100, "unit_cents": 250},
            {"item_code": "GLOVES-L", "qty": 50, "unit_cents": 900},
        ],
        expected_at="2026-12-30",
    )


def approved_order(conn: sqlite3.Connection) -> dict:
    order = draft_order(conn)
    return purchasing.approve_purchase_order(conn, order["number"])


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "supplier_payments",
        "supplier_invoice_lines",
        "supplier_invoices",
        "purchase_receipt_lines",
        "purchase_receipts",
        "purchase_order_lines",
        "purchase_orders",
        "suppliers",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        purchasing.list_suppliers(conn)
    apply_purchasing_schema(conn)
    apply_purchasing_schema(conn)  # idempotent
    assert purchasing.list_suppliers(conn) == []
    conn.execute("DROP TABLE supplier_payments")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_purchasing_schema(conn)


def test_supplier_registry_and_closure(pconn: sqlite3.Connection) -> None:
    supplier = purchasing.get_supplier(pconn, "film-co")
    assert supplier["payment_terms_days"] == 45
    assert supplier["status"] == "active"
    with pytest.raises(ConflictError):
        purchasing.create_supplier(pconn, code="FILM-CO", name="Duplicate")
    with pytest.raises(ValidationError):
        purchasing.create_supplier(pconn, code="BAD", name="Bad", payment_terms_days=400)
    closed = purchasing.set_supplier_status(pconn, "GLOVE-CO", status="closed")
    assert closed["closed_at"]
    assert purchasing.set_supplier_status(pconn, "GLOVE-CO", status="closed")["status"] == "closed"
    with pytest.raises(StateError):
        purchasing.create_purchase_order(pconn, supplier_code="GLOVE-CO")
    purchasing.set_supplier_status(pconn, "GLOVE-CO", status="active")
    assert [s["code"] for s in purchasing.list_suppliers(pconn, search="film")] == ["FILM-CO"]


def test_order_lifecycle_and_frozen_lines(pconn: sqlite3.Connection) -> None:
    order = draft_order(pconn)
    assert order["number"].startswith("PO-")
    assert order["status"] == "draft"
    assert order["total_cents"] == 100 * 250 + 50 * 900
    order = purchasing.add_order_line(
        pconn, order["number"], item_code="LABELS", qty=10, unit_cents=100
    )
    assert [line["line_no"] for line in order["lines"]] == [1, 2, 3]
    order = purchasing.remove_order_line(pconn, order["number"], 3)
    assert len(order["lines"]) == 2
    with pytest.raises(NotFoundError):
        purchasing.remove_order_line(pconn, order["number"], 3)
    with pytest.raises(StateError):
        purchasing.receive_purchase_order(
            pconn, order["number"], lines=[{"line_no": 1, "qty_received": 10}]
        )
    approved = purchasing.approve_purchase_order(pconn, order["number"])
    assert approved["approved_at"]
    with pytest.raises(StateError):
        purchasing.add_order_line(pconn, order["number"], item_code="X", qty=1, unit_cents=1)
    with pytest.raises(StateError):
        purchasing.approve_purchase_order(pconn, order["number"])
    empty = purchasing.create_purchase_order(pconn, supplier_code="FILM-CO")
    with pytest.raises(StateError):
        purchasing.approve_purchase_order(pconn, empty["number"])
    cancelled = purchasing.cancel_purchase_order(pconn, empty["number"], reason="no longer needed")
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_reason"] == "no longer needed"


def test_receiving_partial_rejected_and_over(pconn: sqlite3.Connection) -> None:
    order = approved_order(pconn)
    result = purchasing.receive_purchase_order(
        pconn,
        order["number"],
        lines=[
            {"line_no": 1, "qty_received": 60, "qty_rejected": 5},
            {"line_no": 2, "qty_received": 50},
        ],
        at="2026-12-20T08:00:00Z",
        reference="DN-1",
    )
    assert result["status"] == "partially_received"
    assert result["receipt_id"]
    line1 = result["lines"][0]
    assert (line1["qty_received"], line1["qty_rejected"], line1["qty_outstanding"]) == (60, 5, 40)
    with pytest.raises(StateError):
        purchasing.cancel_purchase_order(pconn, order["number"])
    with pytest.raises(ValidationError):
        purchasing.receive_purchase_order(
            pconn, order["number"], lines=[{"line_no": 1, "qty_received": 0}]
        )
    with pytest.raises(NotFoundError):
        purchasing.receive_purchase_order(
            pconn, order["number"], lines=[{"line_no": 9, "qty_received": 1}]
        )
    result = purchasing.receive_purchase_order(
        pconn,
        order["number"],
        lines=[{"line_no": 1, "qty_received": 45}],
        at="2026-12-21T08:00:00Z",
    )
    assert result["status"] == "received"
    assert result["lines"][0]["qty_over"] == 5


def test_invoice_terms_duplicate_and_wrong_supplier(pconn: sqlite3.Connection) -> None:
    order = approved_order(pconn)
    invoice = purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="INV-88",
        purchase_order_number=order["number"],
        lines=[
            {"line_no": 1, "qty": 60, "unit_cents": 260},
            {"line_no": None, "qty": 1, "unit_cents": 1500, "description": "freight"},
        ],
        issued_at="2026-12-28",
    )
    assert invoice["due_at"] == "2027-02-11"  # 45-day terms
    assert invoice["total_cents"] == 60 * 260 + 1500
    assert invoice["status"] == "open"
    with pytest.raises(ConflictError):
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="FILM-CO",
            invoice_number="INV-88",
            purchase_order_number=order["number"],
            lines=[{"line_no": 1, "qty": 1, "unit_cents": 250}],
            issued_at="2026-12-28",
        )
    with pytest.raises(ConflictError):
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="GLOVE-CO",
            invoice_number="INV-1",
            purchase_order_number=order["number"],
            lines=[{"line_no": 1, "qty": 1, "unit_cents": 250}],
            issued_at="2026-12-28",
        )
    draft = draft_order(pconn)
    with pytest.raises(StateError):
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="FILM-CO",
            invoice_number="INV-89",
            purchase_order_number=draft["number"],
            lines=[{"line_no": 1, "qty": 1, "unit_cents": 250}],
            issued_at="2026-12-28",
        )


def test_payments_void_and_outstanding(pconn: sqlite3.Connection) -> None:
    order = approved_order(pconn)
    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="INV-88",
        purchase_order_number=order["number"],
        lines=[{"line_no": 1, "qty": 100, "unit_cents": 250}],
        issued_at="2026-12-28",
        due_at="2027-01-15",
    )
    with pytest.raises(ConflictError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-88", amount_cents=25_001)
    paid = purchasing.record_supplier_payment(
        pconn, "FILM-CO", "INV-88", amount_cents=10_000, paid_at="2027-01-10", reference="BANK-1"
    )
    assert paid["status"] == "partially_paid"
    assert paid["outstanding_cents"] == 15_000
    with pytest.raises(StateError):
        purchasing.void_supplier_invoice(pconn, "FILM-CO", "INV-88")
    paid = purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-88", amount_cents=15_000)
    assert paid["status"] == "paid"
    assert purchasing.list_supplier_invoices(pconn, outstanding_only=True) == []

    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="INV-90",
        purchase_order_number=order["number"],
        lines=[{"line_no": 2, "qty": 50, "unit_cents": 900}],
        issued_at="2026-12-28",
    )
    voided = purchasing.void_supplier_invoice(
        pconn, "FILM-CO", "INV-90", reason="duplicate billing"
    )
    assert voided["status"] == "void"
    assert voided["outstanding_cents"] == 0
    with pytest.raises(StateError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-90", amount_cents=1)


def test_three_way_match_variances(pconn: sqlite3.Connection) -> None:
    order = approved_order(pconn)
    purchasing.receive_purchase_order(
        pconn,
        order["number"],
        lines=[{"line_no": 1, "qty_received": 100}, {"line_no": 2, "qty_received": 40}],
        at="2026-12-20T08:00:00Z",
    )
    purchasing.record_supplier_invoice(
        pconn,
        supplier_code="FILM-CO",
        invoice_number="INV-88",
        purchase_order_number=order["number"],
        lines=[
            {"line_no": 1, "qty": 100, "unit_cents": 260},
            {"line_no": 2, "qty": 50, "unit_cents": 900},
            {"line_no": None, "qty": 1, "unit_cents": 1500, "description": "freight"},
        ],
        issued_at="2026-12-28",
    )
    match = purchasing.three_way_match(pconn, purchase_order_number=order["number"])
    by_line = {row["line_no"]: row for row in match["lines"]}
    assert by_line[1]["status"] == "price_variance"
    assert by_line[1]["price_variance_cents"] == 100 * 10
    assert by_line[2]["status"] == "invoiced_over_received"
    assert match["unmatched_charges_cents"] == 1500
    assert match["variance_count"] == 2
    # A void invoice stops counting as billed.
    purchasing.void_supplier_invoice(pconn, "FILM-CO", "INV-88")
    match = purchasing.three_way_match(pconn, purchase_order_number=order["number"])
    assert match["invoiced_cents"] == 0
    assert match["unmatched_charges_cents"] == 0


def test_payables_aging_buckets(pconn: sqlite3.Connection) -> None:
    order = approved_order(pconn)
    for number, due, cents in [
        ("INV-A", "2027-02-01", 1000),
        ("INV-B", "2026-12-20", 2000),
        ("INV-C", "2026-10-01", 4000),
    ]:
        purchasing.record_supplier_invoice(
            pconn,
            supplier_code="FILM-CO",
            invoice_number=number,
            purchase_order_number=order["number"],
            lines=[{"line_no": None, "qty": 1, "unit_cents": cents}],
            issued_at="2026-09-01",
            due_at=due,
        )
    purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-B", amount_cents=500)
    aging = purchasing.payables_aging(pconn, as_of="2027-01-15")
    assert aging["current"] == 1000
    assert aging["days_1_30"] == 1500
    assert aging["days_90_plus"] == 4000
    assert aging["total_cents"] == 6500
    assert aging["open_invoices"] == 3
    assert aging["suppliers"][0]["supplier_code"] == "FILM-CO"
    assert aging["suppliers"][0]["total_display"]


def test_hostile_inputs_are_typed(pconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        purchasing.create_purchase_order(
            pconn,
            supplier_code="FILM-CO",
            lines=[{"item_code": "X", "qty": True, "unit_cents": 1}],
        )
    with pytest.raises(ValidationError):
        purchasing.create_purchase_order(
            pconn,
            supplier_code="FILM-CO",
            lines=[{"item_code": "X", "qty": 10**12, "unit_cents": 1}],
        )
    order = approved_order(pconn)
    with pytest.raises(ValidationError):
        purchasing.receive_purchase_order(
            pconn,
            order["number"],
            lines=[{"line_no": 1, "qty_received": 1}],
            at="2999-01-01T00:00:00Z",
        )
    with pytest.raises(ValidationError):
        purchasing.payables_aging(pconn, as_of="15/01/2027")
