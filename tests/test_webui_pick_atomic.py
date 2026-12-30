"""One Pick press is all or nothing.

"Pick everything reserved" picks allocation after allocation in a
single submit. If a later allocation refuses -- its lot was
quarantined after confirmation -- the earlier picks must not stay
picked under a refusal that says nothing was changed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import orders, webui
from frostline.errors import FrostlineError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)


def _allocation_statuses(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT status FROM allocations ORDER BY id").fetchall()
    return [str(row["status"]) for row in rows]


def _stock(conn: sqlite3.Connection) -> tuple[int, int]:
    row = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS qty, "
        "COALESCE(SUM(reserved_units), 0) AS reserved FROM stock"
    ).fetchone()
    return int(row["qty"]), int(row["reserved"])


def test_pick_refusal_leaves_every_allocation_reserved(tmp_path: Path) -> None:
    conn = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(conn, "FZ-01")
    first_place = seed_location(conn, chamber, "A-01-1")
    second_place = seed_location(conn, chamber, "A-01-2")
    customer = seed_customer(conn, "HARBOUR")
    product = seed_product(conn, customer, "SALMON-5KG")
    # 10 units in each place; an order for 15 reserves both lots.
    good_lot = seed_lot(conn, product, "LOT-A", expiry_date="2027-06-30")
    held_lot = seed_lot(conn, product, "LOT-B", expiry_date="2027-07-31")
    seed_stock_row(conn, lot_id=good_lot, location_id=first_place, qty=10)
    seed_stock_row(conn, lot_id=held_lot, location_id=second_place, qty=10)
    orders.create_order(
        conn,
        customer_code="HARBOUR",
        reference="ORD-15",
        lines=[("SALMON-5KG", 15)],
        actor="sam",
    )
    orders.confirm_order(conn, "ORD-15", actor="sam")
    assert _allocation_statuses(conn) == ["reserved", "reserved"]
    assert _stock(conn) == (20, 15)

    # The second lot is quarantined after confirmation, so its
    # pick refuses after the first allocation would have picked.
    conn.execute("UPDATE lots SET status = 'quarantine' WHERE id = ?", (held_lot,))
    conn.commit()
    with pytest.raises(FrostlineError, match="quarantine"):
        webui._order_action(conn, {"reference": "ORD-15", "action": "pick"}, "sam")
    assert _allocation_statuses(conn) == ["reserved", "reserved"]
    assert _stock(conn) == (20, 15)
    assert orders.get_order(conn, "ORD-15")["status"] == "confirmed"

    # Released again, the same press picks all 15: 20 - 15 = 5 left.
    conn.execute("UPDATE lots SET status = 'available' WHERE id = ?", (held_lot,))
    conn.commit()
    message = webui._order_action(conn, {"reference": "ORD-15", "action": "pick"}, "sam")
    assert "picked" in message
    assert _allocation_statuses(conn) == ["picked", "picked"]
    assert _stock(conn) == (5, 0)
    conn.close()
