"""Review round 57: hold fences wired into operating transactions.

Every hold register ships a ``refuse_if_*`` fence, but no operating
transaction consulted any of them: a customer on credit hold could
still confirm orders and reserve stock. Confirmation now consults
the credit and customer fences inside its transaction.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from tests.test_orders import add_lot, seed_warehouse, stock_row

from frostline import credithold, customerhold, orders
from frostline.credithold_schema import apply_credithold_schema
from frostline.customerhold_schema import apply_customerhold_schema
from frostline.errors import StateError

AS_OF = date(2026, 12, 26)


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, lot_code="LOT-1", expiry="2027-06-01", qty=50)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 10)])
    return conn


def test_credit_hold_refuses_order_confirmation(
    warehouse: sqlite3.Connection,
) -> None:
    apply_credithold_schema(warehouse)
    credithold.place_hold(warehouse, "ACME", "Invoices 60 days overdue", actor="ops")
    with pytest.raises(StateError, match="credit hold"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    # Nothing reserved, order still a draft.
    assert stock_row(warehouse, 1)["reserved_units"] == 0
    assert orders.get_order(warehouse, "ORD-1")["status"] == "draft"


def test_customer_hold_refuses_order_confirmation(
    warehouse: sqlite3.Connection,
) -> None:
    apply_customerhold_schema(warehouse)
    customerhold.place_hold(
        warehouse,
        "ACME",
        "Regulatory suspension",
        category="compliance",
        severity="critical",
        actor="ops",
    )
    with pytest.raises(StateError, match="hold"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    assert stock_row(warehouse, 1)["reserved_units"] == 0


def test_released_credit_hold_lets_confirmation_proceed(
    warehouse: sqlite3.Connection,
) -> None:
    apply_credithold_schema(warehouse)
    hold = credithold.place_hold(warehouse, "ACME", "Overdue", actor="ops")
    credithold.release_hold(warehouse, hold["id"], actor="ops")
    detail = orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    assert detail["status"] == "confirmed"
    assert stock_row(warehouse, 1)["reserved_units"] == 10
