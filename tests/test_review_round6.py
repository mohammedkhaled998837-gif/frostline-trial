"""Round-6 adversarial review: returns, pallets, tempering, audit.

Each test pins an invariant the round-6 domains claim: typed hostile
inputs, terminal records staying terminal, credit notes not being
spent twice, units never promised twice, secrets never exported, and
exports never following a planted symlink. Concurrency cases use the
round-4 sync-hook harness so the dangerous interleaving is forced.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    audit,
    audit_query,
    pallets,
    pallets_reports,
    returns,
    returns_inspection,
    tempering,
    tempering_reports,
)
from frostline import db as db_module
from frostline.errors import (
    ConflictError,
    FrostlineError,
    InsufficientStockError,
    StateError,
    ValidationError,
)
from frostline.inventory_queries import verify_inventory
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)
from review_round4_helpers import assert_one_winner, race, sync_at_transaction

EXPIRY = "2027-06-01"
START = "2026-12-20T06:00:00Z"


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    return conn


def authorize(conn: sqlite3.Connection, qty: int = 10) -> str:
    result = returns.authorize_return(
        conn,
        customer_code="ACME",
        lines=[{"sku": "SKU-1", "qty": qty, "unit_value_cents": 1250}],
        reason="damaged in transit",
    )
    return str(result["number"])


def seed_credit_note(conn: sqlite3.Connection, number: str, *, status: str = "open") -> None:
    customer = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, created_at) "
        "VALUES (?, ?, 'issued', '2026-12-01T00:00:00Z')",
        (customer["id"], f"INV-{number}"),
    )
    conn.execute(
        "INSERT INTO credit_notes (customer_id, invoice_id, number, status, "
        "amount_cents, reason, issued_at, created_at) VALUES (?, ?, ?, ?, 6750, "
        "'return', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')",
        (customer["id"], int(cursor.lastrowid or 0), number, status),
    )
    conn.commit()


def inspected_return(conn: sqlite3.Connection, qty: int = 2) -> str:
    number = authorize(conn, qty=qty)
    returns.receive_return(conn, number, sku="SKU-1", qty=qty, location_code="Q-01")
    returns_inspection.inspect_return(
        conn,
        number,
        sku="SKU-1",
        disposition="restock",
        qty=qty,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    return number


# -- returns -----------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        {"sku": "SKU-1", "qty": True, "unit_value_cents": 100},
        {"sku": "SKU-1", "qty": 1.9, "unit_value_cents": 100},
        {"sku": "SKU-1", "qty": "5", "unit_value_cents": 100},
        {"sku": "SKU-1", "qty": 5, "unit_value_cents": 10.9},
        {"sku": "SKU-1", "qty": 5, "unit_value_cents": -0.5},
        {"sku": "SKU-1", "qty": 5, "unit_value_cents": True},
    ],
)
def test_return_line_numbers_are_not_silently_coerced(
    warehouse: sqlite3.Connection, line: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        returns.authorize_return(
            warehouse, customer_code="ACME", lines=[line], reason="hostile numbers"
        )
    assert returns.list_returns(warehouse) == []


def test_void_credit_note_cannot_be_recorded(warehouse: sqlite3.Connection) -> None:
    number = inspected_return(warehouse)
    seed_credit_note(warehouse, "CN-VOID", status="void")
    with pytest.raises((StateError, ConflictError)):
        returns_inspection.record_credit_note(warehouse, number, credit_note_number="CN-VOID")


def test_credit_note_cannot_be_spent_on_two_returns(
    warehouse: sqlite3.Connection,
) -> None:
    first = inspected_return(warehouse)
    second = inspected_return(warehouse)
    seed_credit_note(warehouse, "CN-1")
    returns_inspection.record_credit_note(warehouse, first, credit_note_number="CN-1")
    with pytest.raises(ConflictError):
        returns_inspection.record_credit_note(warehouse, second, credit_note_number="CN-1")
    with pytest.raises(ConflictError):
        returns_inspection.close_return(warehouse, second, credit_note_number="CN-1")


def test_quarantine_disposition_needs_units_still_present(
    warehouse: sqlite3.Connection,
) -> None:
    number = authorize(warehouse, qty=5)
    received = returns.receive_return(warehouse, number, sku="SKU-1", qty=5, location_code="Q-01")
    lot_id = received["lines"][0]["lot_id"]
    # The units vanish outside the RMA (shrinkage / external write-off):
    # inspection must not disposition phantom units and close clean.
    warehouse.execute("UPDATE stock SET qty_units = 0 WHERE lot_id = ?", (lot_id,))
    warehouse.commit()
    with pytest.raises(StateError):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="quarantine",
            qty=5,
            reason="suspect temperature abuse",
        )


def test_concurrent_inspection_dispositions_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "returns.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    number = authorize(conn, qty=5)
    returns.receive_return(conn, number, sku="SKU-1", qty=5, location_code="Q-01")
    conn.close()

    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: returns_inspection.inspect_return(
                c,
                number,
                sku="SKU-1",
                disposition="quarantine",
                qty=5,
                reason="suspect",
            ),
            lambda c: returns_inspection.inspect_return(
                c,
                number,
                sku="SKU-1",
                disposition="quarantine",
                qty=5,
                reason="suspect",
            ),
        ],
    )
    assert_one_winner(outcomes, FrostlineError)
    conn = db_module.connect(path)
    try:
        assert returns.get_return(conn, number)["quarantined_qty"] == 5
        assert verify_inventory(conn)["ok"]
    finally:
        conn.close()


# -- pallets -----------------------------------------------------------------


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> sqlite3.Connection:
    seed_customer(conn, "ACME")
    return conn


def make_type(conn: sqlite3.Connection, code: str = "EUR", **kwargs: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {"name": "EUR pallet", "deposit_cents": 1250}
    defaults.update(kwargs)
    return pallets.create_pallet_type(conn, code=code, **defaults)


def test_retired_pallet_type_is_terminal(pconn: sqlite3.Connection) -> None:
    make_type(pconn)
    pallets.record_movement(pconn, "EUR", kind="received_in", qty=10)
    pallets.record_movement(pconn, "EUR", kind="shipped_out", qty=4, customer_code="ACME")
    pallets.retire_pallet_type(pconn, "EUR")
    with pytest.raises(StateError):
        pallets.update_pallet_type(pconn, "EUR", deposit_cents=9999)
    rows = pallets_reports.customer_balance(pconn, "ACME", type_code="EUR")
    assert rows[0]["liability_cents"] == 4 * 1250


def test_customer_balance_skips_non_exchangeable_types(
    pconn: sqlite3.Connection,
) -> None:
    make_type(pconn, "ONE-WAY", exchangeable=False, deposit_cents=0)
    pallets.record_movement(pconn, "ONE-WAY", kind="received_in", qty=10)
    assert pallets_reports.customer_balance(pconn, "ACME", type_code="ONE-WAY") == []


def test_pallet_verify_flags_shape_breaking_movements(
    pconn: sqlite3.Connection,
) -> None:
    # Schema CHECKs already refuse unknown kinds and non-positive
    # quantities; shape breaks that fit the CHECKs (a repaired
    # movement naming a customer, shipped_out with nobody named)
    # must still surface in the replay.
    make_type(pconn)
    type_id = pconn.execute("SELECT id FROM pallet_types WHERE code = 'EUR'").fetchone()["id"]
    customer_id = pconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"]
    pconn.execute(
        "INSERT INTO pallet_movements (pallet_type_id, kind, qty, customer_id, "
        "actor, occurred_at, created_at) VALUES (?, 'repaired', 5, ?, 'ops', "
        "'2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
        (type_id, customer_id),
    )
    pconn.execute(
        "INSERT INTO pallet_movements (pallet_type_id, kind, qty, actor, "
        "occurred_at, created_at) VALUES (?, 'shipped_out', 5, 'ops', "
        "'2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z')",
        (type_id,),
    )
    pconn.commit()
    result = pallets_reports.verify_pallets(pconn)
    assert not result["ok"]
    assert len(result["violations"]) >= 2


def test_pallet_movement_blank_customer_is_validation_error(
    pconn: sqlite3.Connection,
) -> None:
    make_type(pconn)
    with pytest.raises(ValidationError):
        pallets.record_movement(pconn, "EUR", kind="received_in", qty=5, customer_code="")


def test_concurrent_pallet_shipments_cannot_oversell_stock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pallets.db"
    conn = db_module.connect(path)
    seed_customer(conn, "ACME")
    make_type(conn)
    pallets.record_movement(conn, "EUR", kind="received_in", qty=10)
    conn.close()

    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: pallets.record_movement(
                c, "EUR", kind="shipped_out", qty=10, customer_code="ACME"
            ),
            lambda c: pallets.record_movement(
                c, "EUR", kind="shipped_out", qty=10, customer_code="ACME"
            ),
        ],
    )
    assert_one_winner(outcomes, FrostlineError)
    conn = db_module.connect(path)
    try:
        assert pallets_reports.stock_on_hand(conn, "EUR")["stock_on_hand"] == 0
        assert pallets_reports.verify_pallets(conn)["ok"]
    finally:
        conn.close()


# -- tempering ---------------------------------------------------------------


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> dict[str, int]:
    seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    seed_chamber(
        conn,
        "CHILL-1",
        kind="chiller",
        temp_min_milli=-5_000,
        temp_max_milli=5_000,
        target_milli=0,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "FZ-01-A1")
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    return {"lot_id": lot_id, "location_id": location_id}


def schedule_blast(
    conn: sqlite3.Connection, lot_id: int, units: int = 40, **overrides: Any
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "kind": "blast_freeze",
        "chamber_code": "BLAST-1",
        "lines": [(lot_id, units)],
        "target_core_milli": -18_000,
        "planned_minutes": 240,
        "scheduled_start_at": START,
        "rate_cents_per_unit_hour": 12,
    }
    kwargs.update(overrides)
    return tempering.schedule_job(conn, **kwargs)


def test_tempering_huge_planned_minutes_is_typed_error(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    with pytest.raises(ValidationError):
        schedule_blast(conn, seeded["lot_id"], planned_minutes=10**15)


def test_tempering_absurd_tolerance_is_rejected(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    with pytest.raises(ValidationError):
        tempering.schedule_job(
            conn,
            kind="temper",
            chamber_code="CHILL-1",
            lines=[(seeded["lot_id"], 10)],
            target_core_milli=0,
            planned_minutes=60,
            scheduled_start_at=START,
            tolerance_milli=80_000,
        )


def test_tempering_charge_overflow_is_typed_and_job_stays_running(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    job = schedule_blast(conn, seeded["lot_id"], units=40, rate_cents_per_unit_hour=2**62)
    tempering.start_job(conn, job["number"], at=START)
    with pytest.raises(ValidationError):
        tempering.complete_job(
            conn,
            job["number"],
            achieved_core_milli=-20_000,
            at="2026-12-20T08:00:00Z",
        )
    assert tempering_reports.get_job(conn, job["number"])["status"] == "running"


def test_tempering_start_cannot_double_commit_after_stock_drop(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    tempering_reports.set_chamber_limit(conn, "BLAST-1", max_concurrent_jobs=2)
    first = schedule_blast(conn, seeded["lot_id"], units=40)
    second = schedule_blast(conn, seeded["lot_id"], units=40)
    # Stock drops below the two commitments combined (shrinkage/write-off).
    conn.execute("UPDATE stock SET qty_units = 70 WHERE lot_id = ?", (seeded["lot_id"],))
    conn.commit()
    tempering.start_job(conn, first["number"], at=START)
    with pytest.raises(InsufficientStockError):
        tempering.start_job(conn, second["number"], at=START)


def test_tempering_utilization_period_end_of_time_is_typed(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    with pytest.raises(ValidationError):
        tempering_reports.chamber_utilization(
            conn, period_start="9999-12-31", period_end="9999-12-31"
        )


def test_concurrent_tempering_starts_respect_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tempering.db"
    conn = db_module.connect(path)
    seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "FZ-01-A1")
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    first = schedule_blast(conn, lot_id, units=10)["number"]
    second = schedule_blast(conn, lot_id, units=10)["number"]
    conn.close()

    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: tempering.start_job(c, first, at=START),
            lambda c: tempering.start_job(c, second, at=START),
        ],
    )
    assert_one_winner(outcomes, FrostlineError)


# -- audit -------------------------------------------------------------------


def seed_audit(conn: sqlite3.Connection) -> None:
    audit.record(
        conn,
        actor="ops-alice",
        action="order.create",
        entity="order",
        entity_id="ORD-1",
        detail={"units": 3},
    )
    conn.commit()


def test_audit_prefix_matching_is_case_sensitive(conn: sqlite3.Connection) -> None:
    seed_audit(conn)
    assert audit_query.query_audit(conn, actor_prefix="ops-")["total_matching"] == 1
    assert audit_query.query_audit(conn, actor_prefix="OPS-")["total_matching"] == 0
    assert audit_query.query_audit(conn, action_prefix="ORDER.")["total_matching"] == 0


def test_audit_top_level_list_detail_secrets_are_redacted(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, "
        "created_at) VALUES ('ops', 'order.create', 'order', 'ORD-9', ?, "
        "'2026-12-20T08:00:00Z')",
        (json.dumps([{"api_token": "sekrit-value"}]),),
    )
    conn.commit()
    entries = audit_query.query_audit(conn)["entries"]
    assert "sekrit-value" not in json.dumps(entries)
    target = tmp_path / "audit.json"
    audit_query.export_audit(conn, target, export_format="json")
    assert "sekrit-value" not in target.read_text(encoding="utf-8")


def test_audit_csv_whitespace_formula_is_neutralized(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    # Seeded directly: audit.record trims actor names, but imported or
    # legacy rows can still carry a leading-space formula payload.
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, "
        "created_at) VALUES (' =2+2', 'order.create', 'order', 'ORD-1', '{}', "
        "'2026-12-20T08:00:00Z')"
    )
    conn.commit()
    target = tmp_path / "audit.csv"
    audit_query.export_audit(conn, target)
    text = target.read_text(encoding="utf-8")
    assert ", =2+2," not in text
    assert "' =2+2" in text or "'=2+2" in text


def test_audit_export_refuses_symlink_target(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_audit(conn)
    victim = tmp_path / "victim.txt"
    link = tmp_path / "audit.csv"
    link.symlink_to(victim)
    with pytest.raises(ConflictError):
        audit_query.export_audit(conn, link)
    assert not victim.exists()
    victim.write_text("keep me", encoding="utf-8")
    with pytest.raises(ConflictError):
        audit_query.export_audit(conn, link, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "keep me"


def test_audit_export_directory_target_is_typed_error(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_audit(conn)
    with pytest.raises(FrostlineError):
        audit_query.export_audit(conn, tmp_path, overwrite=True)


def test_audit_until_end_of_time_does_not_overflow(conn: sqlite3.Connection) -> None:
    seed_audit(conn)
    result = audit_query.query_audit(conn, until="9999-12-31")
    assert result["total_matching"] == 1


def test_audit_integrity_judges_timestamps_chronologically(
    conn: sqlite3.Connection,
) -> None:
    # 10:00 at +02:00 is 08:00Z, before the 09:00Z entry: in order,
    # even though the stored strings sort the other way.
    for created in ("2026-12-20T10:00:00+02:00", "2026-12-20T09:00:00Z"):
        conn.execute(
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, "
            "created_at) VALUES ('ops', 'order.create', 'order', 'ORD-1', '{}', ?)",
            (created,),
        )
    conn.commit()
    result = audit_query.integrity_check(conn, now="2026-12-21T00:00:00Z")
    assert result["problems"]["out_of_order_timestamps"] == 0
    assert result["ok"]
