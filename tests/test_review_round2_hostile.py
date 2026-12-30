"""Adversarial review regression tests (round 2, hostile input).

Split from test_review_round2.py at the hostile-input seam; the
allocation, laundering, counts, and CSV-import regressions stay there.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from frostline import (
    billing,
    catalog,
    counts,
    counts_damage,
    inventory,
    locations,
    orders,
    orders_fulfilment,
    transfer,
)
from frostline import (
    db as db_module,
)
from frostline.backup import create_backup, restore_backup
from frostline.errors import (
    FrostlineError,
    InsufficientStockError,
    ValidationError,
)
from frostline.money import parse_cents
from frostline.timeutil import format_date, today_utc
from frostline.transfer import export_to_file
from frostline.validation import parse_temp_milli, require_code
from test_review_round2 import build_warehouse, receive_lot

# ---------------------------------------------------------------------------
# Hostile input must fail with typed errors, never crash or allocate hugely
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", "inf", "1e999"])
def test_parse_temp_rejects_non_finite(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_temp_milli(text)


@pytest.mark.parametrize(
    "pattern",
    ["{aisle.foo}", "{rack[0]}", "{rack:100000d}", "{aisle:>100000}", "{unknown}"],
)
def test_bulk_location_pattern_rejects_hostile_patterns(
    conn: sqlite3.Connection, pattern: str
) -> None:
    build_warehouse(conn)
    with pytest.raises(ValidationError):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="B",
            rack_from=1,
            rack_to=1,
            level_from=1,
            level_to=1,
            code_pattern=pattern,
        )


def test_bulk_location_huge_range_rejected_without_materializing(
    conn: sqlite3.Connection,
) -> None:
    build_warehouse(conn)
    with pytest.raises(ValidationError):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="B",
            rack_from=1,
            rack_to=10**9,
            level_from=1,
            level_to=1,
        )


def test_adjust_stock_rejects_non_integer_delta(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = receive_lot(conn, qty=10)
    with pytest.raises(ValidationError):
        inventory.adjust_stock(
            conn,
            lot_id=lot["id"],
            location_code="A-01-1",
            delta=1.5,
            reason="probe",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        inventory.adjust_stock(
            conn,
            lot_id=lot["id"],
            location_code="A-01-1",
            delta=True,
            reason="probe",  # type: ignore[arg-type]
        )


def test_absurd_quantities_and_amounts_are_typed_errors(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = receive_lot(conn, qty=10)
    with pytest.raises(ValidationError):
        inventory.add_stock(conn, lot_id=lot["id"], location_code="A-01-1", qty=10**30)
    with pytest.raises(ValidationError):
        parse_cents("9" * 100)


def test_require_code_rejects_non_ascii_lookalikes() -> None:
    with pytest.raises(ValidationError):
        require_code("ß")
    with pytest.raises(ValidationError):
        require_code("ﬀ-01")


def test_search_wildcards_are_literal_and_limit_validated(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    catalog.create_customer(conn, code="BETA", name="Beta Foods", billing_terms_days=30)
    assert catalog.list_customers(conn, search="%") == []
    assert catalog.list_customers(conn, search="_") == []
    assert catalog.list_products(conn, search="%") == []
    with pytest.raises(ValidationError):
        catalog.list_customers(conn, limit=-1)
    with pytest.raises(ValidationError):
        catalog.list_products(conn, limit=-1)


def test_sql_injection_attempts_are_inert(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    assert catalog.list_customers(conn, search="' OR 1=1 --") == []
    with pytest.raises(ValidationError):
        catalog.get_customer(conn, "ACME' OR '1'='1")
    assert [c["code"] for c in catalog.list_customers(conn)] == ["ACME"]


def test_location_stock_used_units_beyond_one_page(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    product_id = conn.execute("SELECT id FROM products WHERE sku = 'PEAS'").fetchone()["id"]
    location_id = conn.execute("SELECT id FROM locations WHERE code = 'A-01-1'").fetchone()["id"]
    for index in range(205):
        cursor = conn.execute(
            "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, status, "
            "created_at) VALUES (?, ?, '', '', 'available', '')",
            (product_id, f"BULK-{index:03d}"),
        )
        conn.execute(
            "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
            "VALUES (?, ?, 1, 0, '')",
            (int(cursor.lastrowid or 0), location_id),
        )
    conn.commit()
    assert inventory.location_stock(conn, location_code="A-01-1")["used_units"] == 205


def test_explicit_rate_card_outside_effective_window_rejected(
    conn: sqlite3.Connection,
) -> None:
    build_warehouse(conn)
    today = today_utc()
    card = billing.create_rate_card(
        conn,
        name="Expired card",
        effective_from=format_date(today - timedelta(days=60)),
        effective_to=format_date(today - timedelta(days=30)),
        customer_code="ACME",
        storage_cents_per_unit_day=10,
    )
    with pytest.raises(FrostlineError):
        billing.preview_charges(
            conn,
            customer_code="ACME",
            period_start=format_date(today),
            period_end=format_date(today),
            rate_card_id=card["id"],
        )


def test_backup_and_export_path_errors_are_typed(conn: sqlite3.Connection, tmp_path: Path) -> None:
    build_warehouse(conn)
    a_file = tmp_path / "not-a-directory"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(FrostlineError):
        create_backup(conn, directory=a_file)
    with pytest.raises(FrostlineError):
        export_to_file(conn, "customers", tmp_path)
    backup = create_backup(conn, directory=tmp_path / "backups")
    with pytest.raises(FrostlineError):
        restore_backup(backup["path"], tmp_path)


def test_connect_expands_home_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    connection = db_module.connect("~/warehouse.db")
    connection.close()
    assert (tmp_path / "warehouse.db").is_file()
    assert not (tmp_path / "~").exists()


# ---------------------------------------------------------------------------
# Concurrency and ledger integrity pins
# ---------------------------------------------------------------------------


def test_concurrent_confirms_never_over_reserve(tmp_path: Path) -> None:
    db_path = tmp_path / "warehouse.db"
    setup = db_module.connect(db_path)
    build_warehouse(setup)
    receive_lot(setup, qty=100)
    orders.create_order(setup, customer_code="ACME", reference="ORD-A", lines=[("PEAS", 100)])
    orders.create_order(setup, customer_code="ACME", reference="ORD-B", lines=[("PEAS", 100)])
    setup.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def confirm(reference: str) -> None:
        connection = db_module.connect(db_path)
        try:
            barrier.wait(timeout=10)
            orders.confirm_order(connection, reference)
            outcomes.append("confirmed")
        except InsufficientStockError:
            outcomes.append("insufficient")
        except Exception as exc:  # the exception type is the assertion
            outcomes.append(f"untyped:{type(exc).__name__}:{exc}")
        finally:
            connection.close()

    threads = [threading.Thread(target=confirm, args=(ref,)) for ref in ("ORD-A", "ORD-B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["confirmed", "insufficient"]

    check = db_module.connect(db_path)
    try:
        row = check.execute(
            "SELECT qty_units, reserved_units FROM stock WHERE qty_units > 0"
        ).fetchone()
        assert row["qty_units"] == 100
        assert row["reserved_units"] == 100
    finally:
        check.close()


def test_ledger_reconciles_after_mixed_operations(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=100)
    counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS:LOT-1",
        location_code="A-01-1",
        qty=10,
        reason="crushed",
    )
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 30)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocation = confirmed["lines"][0]["allocations"][0]
    orders_fulfilment.report_short_pick(
        conn, "ORD-1", allocation_id=allocation["id"], picked_qty=25, reason="5 missing"
    )
    orders_fulfilment.pack_order(conn, "ORD-1", allow_short=True, note="customer accepted")
    orders_fulfilment.ship_order(conn, "ORD-1", carrier="ColdHaul")
    started = counts.start_count(conn, location_code="A-01-1")
    counts.record_count_line(conn, started["id"], lot_reference="LOT-1", counted_qty=58)
    counts.complete_count(conn, started["id"])
    verification = inventory.verify_inventory(conn)
    assert verification["ok"], verification["drifted"]


def test_cancel_return_restores_storage_accrual(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=100)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 40)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocation = confirmed["lines"][0]["allocations"][0]
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation["id"])
    orders_fulfilment.cancel_order(conn, "ORD-1")
    today = format_date(today_utc())
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start=today, period_end=today
    )
    assert accrual["unit_days"] == 100
    assert inventory.verify_inventory(conn)["ok"]


# Keep transfer import referenced for the import-guard tests above.
assert transfer is not None
