"""Inventory service tests: lots and stock operations."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import inventory
from frostline.errors import (
    CapacityError,
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StateError,
    ValidationError,
)
from inventory_helpers import TODAY, make_lot, seeded

__all__ = ["seeded"]

# --- lots -------------------------------------------------------------------


def test_create_lot_normalizes_codes_and_reports_totals(seeded: sqlite3.Connection) -> None:
    lot = inventory.create_lot(
        seeded,
        customer_code="acme",
        sku="peas",
        lot_code="lot-9",
        expiry_date="2027-01-15",
        received_at="2026-12-20",
    )
    assert lot["lot_code"] == "LOT-9"
    assert lot["customer_code"] == "ACME"
    assert lot["sku"] == "PEAS"
    assert lot["received_at"] == "2026-12-20T00:00:00Z"
    assert lot["on_hand_units"] == 0
    assert lot["status"] == "available"


def test_create_lot_rejects_duplicate_code_per_product(seeded: sqlite3.Connection) -> None:
    make_lot(seeded)
    with pytest.raises(ConflictError, match="already exists"):
        make_lot(seeded)
    # The same lot code under another customer is a different lot.
    other = make_lot(seeded, customer="BETA")
    assert other["customer_code"] == "BETA"


def test_create_lot_validates_inputs(seeded: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        inventory.create_lot(seeded, customer_code="NOPE", sku="PEAS", lot_code="L1")
    with pytest.raises(NotFoundError):
        inventory.create_lot(seeded, customer_code="ACME", sku="NOPE", lot_code="L1")
    with pytest.raises(ValidationError, match="expiry date"):
        make_lot(seeded, expiry="15/01/2027")
    with pytest.raises(ValidationError, match="before the received date"):
        make_lot(seeded, expiry="2026-11-01", received="2026-12-01")
    with pytest.raises(ValidationError, match="lot status"):
        inventory.create_lot(
            seeded, customer_code="ACME", sku="PEAS", lot_code="L2", status="damaged"
        )
    with pytest.raises(StateError, match="discontinued"):
        inventory.create_lot(seeded, customer_code="ACME", sku="OLD", lot_code="L3")


def test_get_or_create_lot_reuses_and_guards_expiry(seeded: sqlite3.Connection) -> None:
    first = make_lot(seeded, expiry="")
    again = inventory.get_or_create_lot(
        seeded,
        customer_code="ACME",
        sku="PEAS",
        lot_code="lot-1",
        expiry_date="2027-06-01",
    )
    assert again["id"] == first["id"]
    assert again["expiry_date"] == "2027-06-01"
    with pytest.raises(ConflictError, match="already has expiry date"):
        inventory.get_or_create_lot(
            seeded,
            customer_code="ACME",
            sku="PEAS",
            lot_code="LOT-1",
            expiry_date="2027-07-01",
        )


def test_find_and_list_lots_with_filters(seeded: sqlite3.Connection) -> None:
    make_lot(seeded, "SOON", expiry="2027-01-10")
    make_lot(seeded, "LATER", expiry="2027-12-01")
    make_lot(seeded, "GONE", expiry="2026-12-01")
    make_lot(seeded, "UNDATED", expiry="")
    found = inventory.find_lot(seeded, customer_code="acme", sku="peas", lot_code="soon")
    assert found["lot_code"] == "SOON"
    with pytest.raises(NotFoundError):
        inventory.find_lot(seeded, customer_code="ACME", sku="PEAS", lot_code="NOPE")

    ordered = [lot["lot_code"] for lot in inventory.list_lots(seeded, customer_code="ACME")]
    assert ordered == ["GONE", "SOON", "LATER", "UNDATED"]
    expiring = inventory.list_lots(seeded, expiring_within_days=30, today=TODAY)
    assert [lot["lot_code"] for lot in expiring] == ["SOON"]
    expired = inventory.list_lots(seeded, expired_only=True, today=TODAY)
    assert [lot["lot_code"] for lot in expired] == ["GONE"]
    assert inventory.list_lots(seeded, status="quarantine") == []


def test_lot_status_transitions_are_guarded(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    with pytest.raises(StateError, match="already available"):
        inventory.set_lot_status(seeded, lot_id=lot["id"], status="available")
    with pytest.raises(StateError, match="still holds 10 units"):
        inventory.set_lot_status(seeded, lot_id=lot["id"], status="depleted")
    quarantined = inventory.set_lot_status(
        seeded, lot_id=lot["id"], status="quarantine", reason="suspect seal"
    )
    assert quarantined["status"] == "quarantine"
    inventory.set_lot_status(seeded, lot_id=lot["id"], status="damaged")
    with pytest.raises(StateError, match="cannot move from damaged to available"):
        inventory.set_lot_status(seeded, lot_id=lot["id"], status="available")
    inventory.remove_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10, kind="dispose")
    depleted = inventory.set_lot_status(seeded, lot_id=lot["id"], status="depleted")
    assert depleted["status"] == "depleted"


def test_lot_status_blocked_by_reservations(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    inventory.reserve_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=4)
    with pytest.raises(StateError, match="4 reserved units"):
        inventory.set_lot_status(seeded, lot_id=lot["id"], status="quarantine")
    inventory.release_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=4)
    assert (
        inventory.set_lot_status(seeded, lot_id=lot["id"], status="quarantine")["status"]
        == "quarantine"
    )


def test_lot_detail_shows_positions(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=30)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A02", qty=5)
    detail = inventory.lot_detail(seeded, lot_id=lot["id"])
    assert detail["on_hand_units"] == 35
    assert [(loc["location_code"], loc["qty_units"]) for loc in detail["locations"]] == [
        ("FZ-A01", 30),
        ("FZ-A02", 5),
    ]
    assert detail["locations"][0]["chamber_code"] == "FZ-01"


# --- stock operations -------------------------------------------------------


def test_add_stock_writes_ledger_and_audit(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    result = inventory.add_stock(
        seeded,
        lot_id=lot["id"],
        location_code="fz-a01",
        qty=40,
        kind="receive",
        reference="AUTH-1",
        actor="sam",
    )
    assert result["qty_units"] == 40
    assert result["available_units"] == 40
    movements = inventory.list_movements(seeded, lot_id=lot["id"])
    assert len(movements) == 1
    assert movements[0]["kind"] == "receive"
    assert movements[0]["qty_units"] == 40
    assert movements[0]["from_location_code"] is None
    assert movements[0]["to_location_code"] == "FZ-A01"
    assert movements[0]["actor"] == "sam"
    audit_rows = seeded.execute(
        "SELECT action FROM audit_log WHERE entity = 'lot' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit_rows] == ["lot.create", "stock.add"]


def test_add_stock_enforces_capacity(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A02", qty=8)
    with pytest.raises(CapacityError, match="holds 8 of 10"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A02", qty=3)
    # Capacity counts every lot at the location, not just this one.
    other = make_lot(seeded, "LOT-2")
    with pytest.raises(CapacityError):
        inventory.add_stock(seeded, lot_id=other["id"], location_code="FZ-A02", qty=3)
    # Unmetered locations (capacity 0) accept any quantity.
    docked = inventory.add_stock(seeded, lot_id=lot["id"], location_code="DOCK-1", qty=500)
    assert docked["qty_units"] == 500


def test_add_stock_enforces_location_and_chamber_status(
    seeded: sqlite3.Connection,
) -> None:
    lot = make_lot(seeded)
    with pytest.raises(StateError, match="FZ-BLK is blocked"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-BLK", qty=1)
    with pytest.raises(StateError, match="chamber FZ-MNT is maintenance"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-M01", qty=1)
    with pytest.raises(NotFoundError):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="NOPE", qty=1)
    with pytest.raises(ValidationError):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=0)


def test_add_stock_enforces_temperature_class(seeded: sqlite3.Connection) -> None:
    peas = make_lot(seeded)
    with pytest.raises(StateError, match="frozen and cannot be stored in chiller"):
        inventory.add_stock(seeded, lot_id=peas["id"], location_code="CH-A01", qty=1)
    with pytest.raises(StateError, match="ambient"):
        inventory.add_stock(seeded, lot_id=peas["id"], location_code="AM-A01", qty=1)
    milk = make_lot(seeded, "MILK-1", sku="MILK", expiry="2027-01-05")
    with pytest.raises(StateError, match="chilled"):
        inventory.add_stock(seeded, lot_id=milk["id"], location_code="FZ-A01", qty=1)
    assert (
        inventory.add_stock(seeded, lot_id=milk["id"], location_code="CH-A01", qty=12)["qty_units"]
        == 12
    )
    # Dock and quarantine locations are exempt from the temperature rule.
    inventory.add_stock(seeded, lot_id=peas["id"], location_code="DOCK-1", qty=5)
    inventory.add_stock(seeded, lot_id=peas["id"], location_code="Q-01", qty=5)


def test_add_stock_rejects_unreceivable_lot(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.set_lot_status(seeded, lot_id=lot["id"], status="expired")
    with pytest.raises(StateError, match="expired and cannot receive stock"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=1)


def test_move_stock_writes_paired_ledger_rows(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="DOCK-1", qty=50)
    result = inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="DOCK-1",
        to_location_code="FZ-A01",
        qty=50,
        reference="PUT-1",
    )
    assert result["from"]["qty_units"] == 0
    assert result["to"]["qty_units"] == 50
    moves = inventory.list_movements(seeded, lot_id=lot["id"], kind="move")
    assert sorted(m["qty_units"] for m in moves) == [-50, 50]
    assert all(m["from_location_code"] == "DOCK-1" for m in moves)
    assert all(m["to_location_code"] == "FZ-A01" for m in moves)
    assert inventory.verify_lot(seeded, lot_id=lot["id"])["ok"]


def test_move_stock_guards(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    inventory.reserve_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=15)
    with pytest.raises(InsufficientStockError, match="available 5"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=6,
        )
    with pytest.raises(ValidationError, match="nothing to move"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="fz-a01",
            qty=1,
        )
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A02", qty=10)
    with pytest.raises(CapacityError, match="holds 10 of 10"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=1,
        )


def test_adjust_stock_by_count_and_delta(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=40)
    counted = inventory.adjust_stock(
        seeded,
        lot_id=lot["id"],
        location_code="FZ-A01",
        new_qty=37,
        reason="cycle count found 3 crushed cases",
        kind="count",
    )
    assert counted["qty_units"] == 37
    assert counted["correction_units"] == -3
    found = inventory.adjust_stock(
        seeded,
        lot_id=lot["id"],
        location_code="FZ-A01",
        delta=2,
        reason="two cases behind the rack",
    )
    assert found["qty_units"] == 39
    movements = inventory.list_movements(seeded, lot_id=lot["id"])
    kinds = [(m["kind"], m["qty_units"]) for m in reversed(movements)]
    assert kinds == [("opening", 40), ("count", -3), ("adjust", 2)]
    assert inventory.verify_lot(seeded, lot_id=lot["id"])["ok"]


def test_adjust_stock_guards(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    inventory.reserve_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=8)
    with pytest.raises(ValidationError, match="exactly one"):
        inventory.adjust_stock(
            seeded,
            lot_id=lot["id"],
            location_code="FZ-A01",
            new_qty=5,
            delta=-5,
            reason="both given",
        )
    with pytest.raises(ValidationError, match="already holds 10"):
        inventory.adjust_stock(
            seeded,
            lot_id=lot["id"],
            location_code="FZ-A01",
            new_qty=10,
            reason="no change",
        )
    with pytest.raises(StateError, match="8 reserved units"):
        inventory.adjust_stock(
            seeded,
            lot_id=lot["id"],
            location_code="FZ-A01",
            new_qty=5,
            reason="counted fewer",
        )
    with pytest.raises(ValidationError, match="would leave -5"):
        inventory.adjust_stock(
            seeded,
            lot_id=lot["id"],
            location_code="FZ-A01",
            delta=-15,
            reason="too far",
        )
    with pytest.raises(ValidationError, match="reason must not be empty"):
        inventory.adjust_stock(
            seeded,
            lot_id=lot["id"],
            location_code="FZ-A01",
            delta=-1,
            reason="  ",
        )


def test_remove_stock_and_reserved_handling(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=30)
    inventory.reserve_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    with pytest.raises(InsufficientStockError, match="available 10"):
        inventory.remove_stock(
            seeded, lot_id=lot["id"], location_code="FZ-A01", qty=11, kind="dispose"
        )
    shipped = inventory.remove_stock(
        seeded,
        lot_id=lot["id"],
        location_code="FZ-A01",
        qty=20,
        kind="ship",
        allow_reserved=True,
        reference="ORD-1",
    )
    assert shipped["qty_units"] == 10
    assert shipped["reserved_units"] == 0
    assert shipped["reserved_released"] == 20
    with pytest.raises(ValidationError, match="movement kind"):
        inventory.remove_stock(
            seeded, lot_id=lot["id"], location_code="FZ-A01", qty=1, kind="receive"
        )
    assert inventory.verify_lot(seeded, lot_id=lot["id"])["ok"]


def test_reserve_and_release_units(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=25)
    reserved = inventory.reserve_units(
        seeded, lot_id=lot["id"], location_code="FZ-A01", qty=25, reference="ORD-9"
    )
    assert reserved["available_units"] == 0
    with pytest.raises(InsufficientStockError):
        inventory.reserve_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=1)
    with pytest.raises(StateError, match="cannot release 26"):
        inventory.release_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=26)
    released = inventory.release_units(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    assert released["reserved_units"] == 15
    # Reservations never enter the movement ledger.
    assert len(inventory.list_movements(seeded, lot_id=lot["id"])) == 1

    held = make_lot(seeded, "HELD")
    inventory.add_stock(seeded, lot_id=held["id"], location_code="Q-01", qty=5)
    inventory.set_lot_status(seeded, lot_id=held["id"], status="quarantine")
    with pytest.raises(StateError, match="quarantine and cannot be reserved"):
        inventory.reserve_units(seeded, lot_id=held["id"], location_code="Q-01", qty=1)
