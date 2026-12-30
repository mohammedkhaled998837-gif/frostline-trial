"""Service tests for damage, quarantine release, and expiry sweeps."""

from __future__ import annotations

import sqlite3

import pytest

from counts_helpers import AS_OF, add_lot, add_stock, lot_status, stock_qty, warehouse
from frostline import counts_damage, counts_expiry
from frostline.errors import (
    CapacityError,
    InsufficientStockError,
    StateError,
    ValidationError,
)

__all__ = ["warehouse"]


# ---------------------------------------------------------------- damage


def test_damage_quarantine_moves_units_and_keeps_split_lot_available(
    warehouse: sqlite3.Connection,
) -> None:
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="A-01-1",
        qty=3,
        reason="crushed cases",
        actor="sam",
    )
    assert event["status"] == "open"
    assert event["quarantine_location_code"] == "Q-01"
    assert stock_qty(warehouse, 1, 1) == 37
    assert stock_qty(warehouse, 1, 3) == 3
    # Most of the lot is still at the pick face, so it stays available.
    assert event["lot_status"] == "available"
    movements = warehouse.execute(
        "SELECT * FROM movements WHERE kind = 'damage' ORDER BY id"
    ).fetchall()
    # Ledger convention: signed pair, -qty at source, +qty at target.
    assert [row["qty_units"] for row in movements] == [-3, 3]
    assert all(row["from_location_id"] == 1 for row in movements)
    assert all(row["to_location_id"] == 3 for row in movements)


def test_damage_quarantine_of_entire_lot_sets_quarantine_status(
    warehouse: sqlite3.Connection,
) -> None:
    warehouse.execute("UPDATE locations SET capacity_units = 100 WHERE code = 'Q-01'")
    warehouse.commit()
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=10,
        reason="temperature abuse",
        quarantine_location_code="Q-01",
    )
    assert stock_qty(warehouse, 2, 1) == 15
    assert event["lot_status"] == "available"
    second = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=15,
        reason="temperature abuse",
        quarantine_location_code="Q-01",
    )
    assert second["lot_status"] == "quarantine"
    assert lot_status(warehouse, 2) == "quarantine"


def test_damage_quarantine_capacity_enforced(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(CapacityError, match="no room"):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-3",
            location_code="A-01-1",
            qty=11,
            reason="leaking",
        )
    with pytest.raises(CapacityError, match="overflow"):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-3",
            location_code="A-01-1",
            qty=11,
            reason="leaking",
            quarantine_location_code="Q-01",
        )
    assert stock_qty(warehouse, 2, 1) == 25
    assert counts_damage.list_damage_events(warehouse) == []


def test_damage_cannot_touch_reserved_units(warehouse: sqlite3.Connection) -> None:
    warehouse.execute("UPDATE stock SET reserved_units = 38 WHERE lot_id = 1")
    warehouse.commit()
    with pytest.raises(InsufficientStockError) as excinfo:
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=3,
            reason="crushed",
        )
    assert excinfo.value.available == 2


def test_damage_dispose_and_return_remove_stock(warehouse: sqlite3.Connection) -> None:
    disposed = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="A-01-1",
        qty=4,
        reason="burst bags",
        disposition="dispose",
    )
    returned = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=5,
        reason="wrong label",
        disposition="return",
    )
    assert stock_qty(warehouse, 1, 1) == 36
    assert stock_qty(warehouse, 2, 1) == 20
    kinds = warehouse.execute("SELECT kind, qty_units FROM movements ORDER BY id").fetchall()
    assert [(row["kind"], row["qty_units"]) for row in kinds] == [
        ("dispose", -4),
        ("return", -5),
    ]
    assert disposed["quarantine_location_code"] == ""
    assert returned["disposition"] == "return"


def test_damage_validation_and_state_guards(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=0,
            reason="x",
        )
    with pytest.raises(ValidationError):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=1,
            reason="  ",
        )
    with pytest.raises(ValidationError):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=1,
            reason="x",
            disposition="burn",
        )
    with pytest.raises(ValidationError, match="not a quarantine"):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=1,
            reason="x",
            quarantine_location_code="A-01-2",
        )
    warehouse.execute("UPDATE lots SET status = 'expired' WHERE id = 1")
    warehouse.commit()
    with pytest.raises(StateError, match="expired"):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-9",
            location_code="A-01-1",
            qty=1,
            reason="x",
        )


def test_damage_without_quarantine_location_in_chamber(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=5, product_id=1, lot_code="LOT-C")
    add_stock(warehouse, lot_id=5, location_id=4, qty=8)
    with pytest.raises(StateError, match="no active quarantine"):
        counts_damage.report_damage(
            warehouse,
            lot_reference="LOT-C",
            location_code="C-01-1",
            qty=2,
            reason="warm",
        )


def test_resolve_damage_and_release_quarantine(warehouse: sqlite3.Connection) -> None:
    warehouse.execute("UPDATE locations SET capacity_units = 100 WHERE code = 'Q-01'")
    warehouse.commit()
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=25,
        reason="suspect seal",
    )
    assert event["lot_status"] == "quarantine"
    with pytest.raises(StateError, match="open damage"):
        counts_damage.release_quarantine(
            warehouse, lot_reference="LOT-3", reason="QA cleared", to_location_code="A-01-2"
        )
    resolved = counts_damage.resolve_damage_event(
        warehouse, event["id"], note="lab passed", actor="qa"
    )
    assert resolved["status"] == "resolved"
    assert resolved["resolution_note"] == "lab passed"
    with pytest.raises(StateError, match="already resolved"):
        counts_damage.resolve_damage_event(warehouse, event["id"])
    released = counts_damage.release_quarantine(
        warehouse, lot_reference="LOT-3", reason="QA cleared", to_location_code="A-01-2"
    )
    assert released["lot_status"] == "available"
    assert released["moved_units"] == 25
    assert stock_qty(warehouse, 2, 2) == 25
    assert stock_qty(warehouse, 2, 3) == 0


def test_release_in_place_and_guards(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(StateError, match="not quarantine"):
        counts_damage.release_quarantine(warehouse, lot_reference="LOT-9", reason="fine")
    warehouse.execute("UPDATE locations SET capacity_units = 100 WHERE code = 'Q-01'")
    warehouse.commit()
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="A-01-1",
        qty=40,
        reason="audit hold",
    )
    counts_damage.resolve_damage_event(warehouse, event["id"], note="cleared")
    with pytest.raises(ValidationError, match="itself a quarantine"):
        counts_damage.release_quarantine(
            warehouse, lot_reference="LOT-9", reason="cleared", to_location_code="Q-01"
        )
    released = counts_damage.release_quarantine(warehouse, lot_reference="LOT-9", reason="cleared")
    assert released["lot_status"] == "available"
    assert released["moved_units"] == 0
    assert stock_qty(warehouse, 1, 3) == 40


def test_damage_summary_and_quarantine_listing(warehouse: sqlite3.Connection) -> None:
    counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="A-01-1",
        qty=3,
        reason="crushed cases",
    )
    counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=2,
        reason="crushed cases",
        disposition="dispose",
    )
    summary = counts_damage.damage_summary(warehouse)
    assert summary["events"] == 2
    assert summary["units"] == 5
    assert summary["open_events"] == 2
    assert summary["by_reason"][0]["reason"] == "crushed cases"
    assert summary["by_customer"][0] == {
        "customer_code": "ACME",
        "events": 2,
        "units": 5,
        "open_events": 2,
    }
    quarantined = counts_damage.quarantined_stock(warehouse)
    assert len(quarantined) == 1
    assert quarantined[0]["lot"] == "ACME:PEAS:LOT-9"
    assert quarantined[0]["qty_units"] == 3
    filtered = counts_damage.list_damage_events(warehouse, disposition="dispose")
    assert len(filtered) == 1
    assert filtered[0]["lot"] == "ACME:CORN:LOT-3"


# ---------------------------------------------------------------- expiry


def test_near_expiry_window_and_units_at_risk(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="SOON", expiry="2027-01-10")
    add_stock(warehouse, lot_id=6, location_id=2, qty=12, reserved=5)
    add_lot(warehouse, lot_id=7, product_id=1, lot_code="LATER", expiry="2027-03-01")
    add_stock(warehouse, lot_id=7, location_id=2, qty=9)
    add_lot(warehouse, lot_id=8, product_id=1, lot_code="GONE", expiry="2026-12-20")
    add_stock(warehouse, lot_id=8, location_id=2, qty=4)
    near = counts_expiry.near_expiry(warehouse, days=30, as_of=AS_OF)
    assert [entry["lot_code"] for entry in near] == ["SOON"]
    assert near[0]["days_to_expiry"] == 15
    assert near[0]["units_at_risk"] == 7
    assert counts_expiry.near_expiry(warehouse, days=30, as_of=AS_OF, customer_code="BETA") == []


def test_expiry_sweep_quarantines_and_flags_reserved(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="OLD-PEAS", expiry="2026-12-20")
    add_stock(warehouse, lot_id=6, location_id=1, qty=14, reserved=4)
    add_lot(warehouse, lot_id=7, product_id=3, lot_code="TODAY", expiry="2026-12-26")
    add_stock(warehouse, lot_id=7, location_id=2, qty=6)
    result = counts_expiry.expiry_sweep(warehouse, as_of=AS_OF, actor="nightly")
    assert result["lots_expired"] == 1
    assert result["units_quarantined"] == 10
    assert result["units_flagged_in_place"] == 0
    assert lot_status(warehouse, 6) == "expired"
    assert lot_status(warehouse, 7) == "available"  # dated today still ships
    assert stock_qty(warehouse, 6, 1) == 4  # reserved units untouched
    assert stock_qty(warehouse, 6, 3) == 10
    flags = result["reserved_red_flags"]
    assert len(flags) == 1
    assert flags[0]["lot"] == "ACME:PEAS:OLD-PEAS"
    assert flags[0]["reserved_units"] == 4
    # A second sweep expires nothing new but still raises the red flag.
    again = counts_expiry.expiry_sweep(warehouse, as_of=AS_OF)
    assert again["lots_expired"] == 0
    assert len(again["reserved_red_flags"]) == 1


def test_expiry_sweep_flags_in_place_without_quarantine_room(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="BIG-OLD", expiry="2026-12-01")
    add_stock(warehouse, lot_id=6, location_id=1, qty=50)
    result = counts_expiry.expiry_sweep(warehouse, as_of=AS_OF)
    assert result["units_quarantined"] == 0
    assert result["units_flagged_in_place"] == 50
    assert lot_status(warehouse, 6) == "expired"
    assert stock_qty(warehouse, 6, 1) == 50


def test_expiry_sweep_no_move_mode(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="OLD-PEAS", expiry="2026-12-20")
    add_stock(warehouse, lot_id=6, location_id=1, qty=5)
    result = counts_expiry.expiry_sweep(warehouse, as_of=AS_OF, move_to_quarantine=False)
    assert result["units_flagged_in_place"] == 5
    assert stock_qty(warehouse, 6, 1) == 5
    assert lot_status(warehouse, 6) == "expired"


def test_dispose_expired_requires_confirmation_and_spares_reserved(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="OLD-PEAS", expiry="2026-12-20")
    add_stock(warehouse, lot_id=6, location_id=1, qty=14, reserved=4)
    counts_expiry.expiry_sweep(warehouse, as_of=AS_OF)
    with pytest.raises(ValidationError, match="confirm"):
        counts_expiry.dispose_expired(warehouse)
    result = counts_expiry.dispose_expired(warehouse, confirm=True)
    assert result["units_disposed"] == 10
    assert stock_qty(warehouse, 6, 3) == 0
    assert stock_qty(warehouse, 6, 1) == 4
    assert lot_status(warehouse, 6) == "expired"
    assert len(result["reserved_red_flags"]) == 1
    movements = warehouse.execute(
        "SELECT qty_units FROM movements WHERE kind = 'dispose'"
    ).fetchall()
    assert [row["qty_units"] for row in movements] == [-10]


def test_dispose_expired_empties_lot_to_depleted(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=6, product_id=1, lot_code="OLD-PEAS", expiry="2026-12-20")
    add_stock(warehouse, lot_id=6, location_id=1, qty=5)
    counts_expiry.expiry_sweep(warehouse, as_of=AS_OF)
    counts_expiry.dispose_expired(warehouse, confirm=True, customer_code="ACME")
    assert lot_status(warehouse, 6) == "depleted"
    assert counts_expiry.expired_stock(warehouse) == []


def test_damage_reported_inside_quarantine_stays_in_place(
    warehouse: sqlite3.Connection,
) -> None:
    add_stock(warehouse, lot_id=1, location_id=3, qty=5)
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="Q-01",
        qty=2,
        reason="found crushed during audit",
    )
    assert event["quarantine_location_code"] == "Q-01"
    assert stock_qty(warehouse, 1, 3) == 5  # nothing moved
    movements = warehouse.execute(
        "SELECT * FROM movements WHERE kind = 'damage' ORDER BY id"
    ).fetchall()
    # In-place damage: signed pair at the same location, netting to zero.
    assert [row["qty_units"] for row in movements] == [-2, 2]
    assert all(row["from_location_id"] == row["to_location_id"] == 3 for row in movements)


def test_damage_list_date_and_customer_filters(
    warehouse: sqlite3.Connection,
) -> None:
    counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-9",
        location_code="A-01-1",
        qty=1,
        reason="crushed",
    )
    today = counts_damage.list_damage_events(warehouse, customer_code="acme")
    assert len(today) == 1
    assert counts_damage.list_damage_events(warehouse, customer_code="BETA") == []
    assert counts_damage.list_damage_events(warehouse, since="2999-01-01") == []
    assert len(counts_damage.list_damage_events(warehouse, until="2999-01-01")) == 1
    summary = counts_damage.damage_summary(warehouse, since="2999-01-01")
    assert summary["events"] == 0
    assert summary["by_disposition"] == []


def test_sweep_counts_units_already_in_quarantine(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(
        warehouse,
        lot_id=6,
        product_id=1,
        lot_code="HELD-OLD",
        expiry="2026-12-01",
        status="quarantine",
    )
    add_stock(warehouse, lot_id=6, location_id=3, qty=4)
    result = counts_expiry.expiry_sweep(warehouse, as_of=AS_OF)
    assert result["lots_expired"] == 1
    assert result["units_quarantined"] == 4
    assert result["lots"][0]["quarantine_locations"] == ["Q-01"]
    assert lot_status(warehouse, 6) == "expired"


def test_release_rejects_full_target_and_blocked_target(
    warehouse: sqlite3.Connection,
) -> None:
    warehouse.execute("UPDATE locations SET capacity_units = 100 WHERE code = 'Q-01'")
    warehouse.execute("UPDATE locations SET capacity_units = 10 WHERE code = 'A-01-2'")
    warehouse.commit()
    event = counts_damage.report_damage(
        warehouse,
        lot_reference="LOT-3",
        location_code="A-01-1",
        qty=25,
        reason="audit hold",
    )
    counts_damage.resolve_damage_event(warehouse, event["id"])
    with pytest.raises(CapacityError):
        counts_damage.release_quarantine(
            warehouse, lot_reference="LOT-3", reason="cleared", to_location_code="A-01-2"
        )
    warehouse.execute("UPDATE locations SET status = 'blocked' WHERE code = 'A-01-2'")
    warehouse.commit()
    with pytest.raises(StateError, match="blocked"):
        counts_damage.release_quarantine(
            warehouse, lot_reference="LOT-3", reason="cleared", to_location_code="A-01-2"
        )
