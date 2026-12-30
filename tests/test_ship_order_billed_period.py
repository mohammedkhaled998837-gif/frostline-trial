"""Shipping into an already invoiced period must not lose the fee.

The clock is fixed at 2027-01-05, after December 2026 was invoiced.
Hand money from the card below (storage 2c per unit-day, shipping
750c per order, everything else 0, no tax): 50 units received on
2026-11-02, so December storage is 50 * 31 * 2 = 3100c and November
storage is 50 * 29 * 2 = 2900c (Nov 2 to Nov 30). One shipped order
adds exactly one 750c shipping fee, on exactly one invoice.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest

from frostline import (
    billing,
    billing_invoices,
    billing_rates,
    orders,
    orders_fulfilment,
    orders_shipping,
)
from frostline.errors import ConflictError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

NOW = "2027-01-05T09:00:00Z"


def _fix_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(billing_rates, "today_utc", lambda: date(2027, 1, 5))
    monkeypatch.setattr(orders_shipping, "now_ts", lambda: NOW)


def _seed_store(conn: sqlite3.Connection) -> None:
    """50 units in store since 2026-11-02, on the ship-fee card."""
    chamber_id = seed_chamber(conn)
    location_id = seed_location(conn, chamber_id, capacity_units=1000)
    customer_id = seed_customer(conn)
    product_id = seed_product(conn, customer_id, "PEAS-1KG")
    lot_id = seed_lot(
        conn, product_id, expiry_date="2027-06-01", received_at="2026-11-02T08:00:00Z"
    )
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=50)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 50, '2026-11-02T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Ship fee card",
        effective_from="2026-11-01",
        storage_cents_per_unit_day=2,
        shipping_cents_per_order=750,
    )


def _pack_order(conn: sqlite3.Connection) -> None:
    """ORD-1 for 4 units, picked and packed, ready to ship."""
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 4)])
    detail = orders.confirm_order(conn, "ORD-1", as_of=date(2026, 12, 26))
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    orders_fulfilment.pack_order(conn, "ORD-1")


def _packed_after_december_invoice(conn: sqlite3.Connection) -> dict:
    """December invoiced first, then ORD-1 packed; returns the invoice.

    Invoicing before the pick keeps December storage at the full
    50 units for all 31 days, whatever day the test itself runs on.
    """
    _seed_store(conn)
    december = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-12-01", period_end="2026-12-31"
    )
    _pack_order(conn)
    return december


def _assert_still_packed_untouched(conn: sqlite3.Connection) -> None:
    order = conn.execute(
        "SELECT status, shipped_at FROM orders WHERE reference = 'ORD-1'"
    ).fetchone()
    assert (order["status"], order["shipped_at"]) == ("packed", "")
    ship_moves = conn.execute("SELECT COUNT(*) AS n FROM movements WHERE kind = 'ship'").fetchone()[
        "n"
    ]
    assert ship_moves == 0
    stock = conn.execute("SELECT qty_units, reserved_units FROM stock").fetchone()
    assert (stock["qty_units"], stock["reserved_units"]) == (46, 0)
    line = conn.execute("SELECT qty_shipped FROM order_lines").fetchone()
    assert line["qty_shipped"] == 0
    allocation = conn.execute("SELECT status FROM allocations").fetchone()
    assert allocation["status"] == "picked"


def test_ship_in_future_refused_and_order_stays_packed(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    _seed_store(conn)
    _pack_order(conn)
    with pytest.raises(ValidationError, match="future"):
        orders_fulfilment.ship_order(conn, "ORD-1", shipped_at="2027-01-06T10:00:00Z")
    _assert_still_packed_untouched(conn)


def test_ship_into_invoiced_december_refused_naming_invoice(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    # December is invoiced before the order ships: storage only,
    # 50 * 31 * 2 = 3100c, and no shipping line yet.
    december = _packed_after_december_invoice(conn)
    assert december["total_cents"] == 3100
    assert [line["kind"] for line in december["lines"]] == ["storage"]

    with pytest.raises(ConflictError, match=re.escape(december["number"])):
        orders_fulfilment.ship_order(conn, "ORD-1", shipped_at="2026-12-28T10:00:00Z")
    _assert_still_packed_untouched(conn)


def test_ship_into_older_uninvoiced_period_passes_fee_on_one_invoice(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    december = _packed_after_december_invoice(conn)
    assert december["total_cents"] == 3100

    # November was never invoiced, so an older ship day there passes.
    detail = orders_fulfilment.ship_order(conn, "ORD-1", shipped_at="2026-11-15T10:00:00Z")
    assert detail["status"] == "shipped"
    assert detail["shipped_at"] == "2026-11-15T10:00:00Z"

    # November: storage 50 * 29 * 2 = 2900c plus one 750c shipping
    # fee = 3650c. December keeps its 3100c and gains no fee, so the
    # fee sits on exactly one invoice.
    november = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    assert november["total_cents"] == 3650
    shipping_lines = conn.execute(
        "SELECT invoices.number AS number, invoice_lines.amount_cents AS amount "
        "FROM invoice_lines JOIN invoices ON invoices.id = invoice_lines.invoice_id "
        "WHERE invoice_lines.kind = 'shipping'"
    ).fetchall()
    assert [(row["number"], row["amount"]) for row in shipping_lines] == [(november["number"], 750)]
    assert billing_invoices.get_invoice(conn, december["number"])["total_cents"] == 3100
