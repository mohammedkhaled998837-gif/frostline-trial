"""Adversarial review round 8: claims, picking waves, lot recall.

Each test either proves a defect found by attacking the round-8
domains (races, arithmetic abuse, lifecycle bypass, hostile input
types) or guards an invariant that already held under the same
attack. Race tests use two real connections to one file database
with the round-4 sync hook forcing the dangerous interleaving.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from frostline import claims, orders, recall, recall_recovery, waves, waves_release
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_order,
    seed_product,
    seed_stock_row,
)
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

TS = "2026-12-20T10:00:00Z"


def seed_warehouse(conn: sqlite3.Connection) -> dict[str, int]:
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    location = seed_location(conn, chamber, "A-01-1", aisle="A", rack="01", level="1")
    customer = seed_customer(conn, "ACME")
    product = seed_product(conn, customer, "SKU-1", temp_class="frozen")
    lot = seed_lot(conn, product, "LOT-1", expiry_date="2027-02-01", received_at=TS)
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=100)
    return {
        "chamber": chamber,
        "location": location,
        "customer": customer,
        "product": product,
        "lot": lot,
    }


def seed_damage(conn: sqlite3.Connection, ids: dict[str, int], qty: int = 50) -> int:
    cursor = conn.execute(
        "INSERT INTO damage_events (lot_id, location_id, qty_units, reason, "
        "disposition, reported_at) VALUES (?, ?, ?, 'warmed', 'dispose', ?)",
        (ids["lot"], ids["location"], qty, TS),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def make_policy(conn: sqlite3.Connection, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "code": "EXC-2026",
        "insurer": "Northgate",
        "coverage_kind": "excursion",
        "deductible_cents": 0,
        "limit_cents": 1_000_000,
        "valid_from": "2026-01-01",
        "valid_to": "2027-12-31",
    }
    values.update(overrides)
    return claims.create_policy(conn, **values)


def make_claim(conn: sqlite3.Connection, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "policy_code": "EXC-2026",
        "cause": "excursion",
        "incident_start_at": "2026-12-20T02:00:00Z",
        "incident_end_at": "2026-12-20T09:00:00Z",
    }
    values.update(overrides)
    return claims.create_claim(conn, **values)


def submitted_claim(
    conn: sqlite3.Connection, ids: dict[str, int], unit_value: int
) -> dict[str, Any]:
    claim = make_claim(conn)
    claims.add_line(
        conn, claim["number"], qty_units=10, unit_value_cents=unit_value, lot_id=ids["lot"]
    )
    return claims.submit_claim(conn, claim["number"])


# ---------------------------------------------------------------- claims


def test_claims_hostile_input_types_are_typed(conn: sqlite3.Connection) -> None:
    ids = seed_warehouse(conn)
    with pytest.raises(ValidationError):
        make_policy(conn, code=123)
    with pytest.raises(ValidationError):
        make_policy(conn, insurer=None)
    with pytest.raises(ValidationError):
        make_policy(conn, coverage_kind=7)
    with pytest.raises(ValidationError):
        make_policy(conn, valid_from=20260101)
    with pytest.raises(ValidationError):
        make_policy(conn, note=5)
    make_policy(conn)
    with pytest.raises(ValidationError):
        make_claim(conn, policy_code=9)
    with pytest.raises(ValidationError):
        make_claim(conn, cause=None)
    with pytest.raises(ValidationError):
        make_claim(conn, description=3)
    with pytest.raises(ValidationError):
        make_claim(conn, incident_start_at=20261220)
    claim = make_claim(conn)
    for bad_lot in (True, "1", 2**70, 1.5):
        with pytest.raises(ValidationError):
            claims.add_line(
                conn,
                claim["number"],
                qty_units=1,
                unit_value_cents=100,
                lot_id=bad_lot,  # type: ignore[arg-type]
            )
    with pytest.raises(ValidationError):
        claims.add_line(
            conn,
            claim["number"],
            qty_units=1,
            unit_value_cents=100,
            lot_id=ids["lot"],
            note=4,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        claims.add_evidence(conn, claim["number"], kind=1, reference="x")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        claims.add_evidence(conn, claim["number"], kind="other", reference=2)  # type: ignore[arg-type]


def test_claims_evidence_reference_abuse(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    make_policy(conn)
    claim = make_claim(conn)
    # Unicode digit lookalikes and absurd digit strings must not crash int().
    for reference in ("²", "١٢٣"):
        claims.add_evidence(conn, claim["number"], kind="excursion", reference=reference)
    with pytest.raises(ValidationError):
        claims.add_evidence(conn, claim["number"], kind="excursion", reference="9" * 5000)
    # The same excursion cited with leading zeros is the same evidence.
    claims.add_evidence(conn, claim["number"], kind="excursion", reference="001")
    with pytest.raises(ConflictError):
        claims.add_evidence(conn, claim["number"], kind="excursion", reference="1")


def test_claims_arithmetic_caps(conn: sqlite3.Connection) -> None:
    ids = seed_warehouse(conn)
    with pytest.raises(ValidationError):
        make_policy(conn, limit_cents=10**15)
    with pytest.raises(ValidationError):
        make_policy(conn, deductible_cents=10**15, limit_cents=10**15)
    make_policy(conn)
    claim = make_claim(conn)
    # A line whose total would overflow SQLite integer arithmetic.
    with pytest.raises(ValidationError):
        claims.add_line(
            conn,
            claim["number"],
            qty_units=10**12,
            unit_value_cents=10**12,
            lot_id=ids["lot"],
        )
    with pytest.raises(ValidationError):
        claims.add_line(
            conn, claim["number"], qty_units=1, unit_value_cents=10**15, lot_id=ids["lot"]
        )
    assert claims.get_claim(conn, claim["number"])["claimed_cents"] == 0


def test_claims_future_incident_refused(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    make_policy(conn, valid_to="9999-12-31")
    with pytest.raises(ValidationError, match="future"):
        make_claim(
            conn,
            incident_start_at="2999-01-01T00:00:00Z",
            incident_end_at="2999-01-01T06:00:00Z",
        )


def test_claims_numbering_survives_hostile_suffix(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    policy = make_policy(conn)
    conn.execute(
        "INSERT INTO insurance_claims (number, policy_id, cause, incident_start_at, "
        "incident_end_at, created_at, updated_at) VALUES (?, ?, 'excursion', ?, ?, ?, ?)",
        (f"CLM-2026-{'9' * 5000}", policy["id"], TS, TS, TS, TS),
    )
    conn.commit()
    assert make_claim(conn)["number"] == "CLM-2026-0001"


def test_claims_double_claim_race_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "claims.db"
    conn = db_module.connect(path)
    ids = seed_warehouse(conn)
    event = seed_damage(conn, ids)
    make_policy(conn)
    first, second = make_claim(conn), make_claim(conn)
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: claims.add_line(
                c, first["number"], qty_units=10, unit_value_cents=100, damage_event_id=event
            ),
            lambda c: claims.add_line(
                c, second["number"], qty_units=10, unit_value_cents=100, damage_event_id=event
            ),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM insurance_claim_lines") == [(1,)]


def test_claims_aggregate_limit_race_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "claims.db"
    conn = db_module.connect(path)
    ids = seed_warehouse(conn)
    make_policy(conn, limit_cents=100_000)
    first = submitted_claim(conn, ids, 8_000)  # net 80_000 each
    second = submitted_claim(conn, ids, 8_000)
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: claims.approve_claim(c, first["number"]),
            lambda c: claims.approve_claim(c, second["number"]),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COALESCE(SUM(approved_cents), 0) FROM insurance_claims") == [
        (80_000,)
    ]


def test_claims_payout_race_never_overpays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "claims.db"
    conn = db_module.connect(path)
    ids = seed_warehouse(conn)
    make_policy(conn)
    claim = submitted_claim(conn, ids, 1_000)
    claims.approve_claim(conn, claim["number"])
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: claims.record_payout(c, claim["number"], amount_cents=10_000),
            lambda c: claims.record_payout(c, claim["number"], amount_cents=10_000),
        ],
    )
    assert_one_winner(outcomes, (StateError, ValidationError))  # type: ignore[arg-type]
    assert query(path, "SELECT payout_cents, status FROM insurance_claims") == [(10_000, "paid")]


# ----------------------------------------------------------------- waves


def make_wave_order(conn: sqlite3.Connection, reference: str = "ORD-1", qty: int = 5) -> dict:
    orders.create_order(conn, customer_code="ACME", reference=reference, lines=[("SKU-1", qty)])
    wave = waves.create_wave(conn)
    waves.add_order(conn, wave["number"], reference)
    return wave


def test_waves_hostile_input_types_are_typed(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    with pytest.raises(ValidationError):
        waves.create_wave(conn, zone=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        waves.create_wave(conn, chamber_code=9)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        waves.list_waves(conn, status=123)  # type: ignore[arg-type]
    assert waves.list_waves(conn, status="PLANNED") == []
    wave = make_wave_order(conn)
    with pytest.raises(ValidationError):
        waves.release_wave(conn, wave["number"], override_credit="yes")  # type: ignore[arg-type]
    waves.release_wave(conn, wave["number"])
    allocation = waves.pick_list(conn, wave["number"])["stops"][0]["lines"][0]
    for bad_id in (True, "1", 2**70, 1.5):
        with pytest.raises(ValidationError):
            waves.pick(conn, wave["number"], allocation_id=bad_id)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            waves.short_pick(
                conn,
                wave["number"],
                allocation_id=bad_id,
                picked_qty=0,
                reason="short",  # type: ignore[arg-type]
            )
    # Nothing was picked by the hostile ids (True must not mean allocation 1).
    assert waves.get_wave(conn, wave["number"])["qty_picked"] == 0
    waves.pick(conn, wave["number"], allocation_id=int(allocation["allocation_id"]))
    assert waves.get_wave(conn, wave["number"])["qty_picked"] == 5


def test_waves_numbering_reconciles_existing(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    year = TS[:4]
    conn.execute(
        "INSERT INTO picking_waves (number, created_at) VALUES (?, ?)",
        (f"WAVE-{year}-0002", TS),
    )
    conn.commit()
    assert waves.create_wave(conn)["number"] == f"WAVE-{year}-0003"


def test_waves_release_adopts_shipped_member(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    wave = make_wave_order(conn)
    conn.execute("UPDATE orders SET status = 'shipped' WHERE reference = 'ORD-1'")
    conn.commit()
    released = waves.release_wave(conn, wave["number"])
    member = released["orders"][0]
    assert member["status"] == "done"
    assert released["status"] == "completed"


def test_waves_cancel_pick_race_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "waves.db"
    conn = db_module.connect(path)
    seed_warehouse(conn)
    wave = make_wave_order(conn)
    waves.release_wave(conn, wave["number"])
    allocation = waves.pick_list(conn, wave["number"])["stops"][0]["lines"][0]
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: waves.cancel_wave(c, wave["number"], reason="replan"),
            lambda c: waves.pick(c, wave["number"], allocation_id=int(allocation["allocation_id"])),
        ],
    )
    # Exactly one wins: a cancelled wave must not have picked units,
    # and a picked wave must not be cancelled.
    assert_one_winner(outcomes, StateError)
    status = query(path, "SELECT status FROM picking_waves")[0][0]
    picked = query(path, "SELECT COALESCE(SUM(qty_picked), 0) FROM order_lines")[0][0]
    assert (status == "cancelled") == (picked == 0)


def test_waves_double_release_never_marks_reserved_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "waves.db"
    conn = db_module.connect(path)
    seed_warehouse(conn)
    wave = make_wave_order(conn)
    conn.close()
    real_confirm = orders.confirm_order
    barrier = threading.Barrier(2)

    def synced_confirm(c: sqlite3.Connection, reference: str, **kwargs: Any) -> Any:
        barrier.wait(timeout=10)
        return real_confirm(c, reference, **kwargs)

    monkeypatch.setattr(waves_release.orders, "confirm_order", synced_confirm)
    outcomes = race(
        path,
        [
            lambda c: waves.release_wave(c, wave["number"]),
            lambda c: waves.release_wave(c, wave["number"]),
        ],
    )
    assert not [o for o in outcomes if isinstance(o, BaseException)], outcomes
    assert query(path, "SELECT status FROM wave_orders") == [("reserved",)]
    for outcome in outcomes:
        assert outcome["release_outcomes"][0]["outcome"] in ("reserved", "already_reserved")


def test_waves_double_membership_race_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "waves.db"
    conn = db_module.connect(path)
    seed_warehouse(conn)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("SKU-1", 5)])
    first, second = waves.create_wave(conn), waves.create_wave(conn)
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: waves.add_order(c, first["number"], "ORD-1"),
            lambda c: waves.add_order(c, second["number"], "ORD-1"),
        ],
    )
    assert_one_winner(outcomes, ConflictError)


# ---------------------------------------------------------------- recall


def seed_recall(conn: sqlite3.Connection) -> tuple[dict[str, int], dict[str, Any]]:
    ids = seed_warehouse(conn)
    order = seed_order(conn, ids["customer"], "ORD-1", status="shipped")
    line = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 30, 30, 30)",
        (order, ids["product"]),
    ).lastrowid
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 30, 'shipped', ?)",
        (line, ids["lot"], ids["location"], TS),
    )
    conn.commit()
    opened = recall.open_recall(
        conn,
        customer_code="ACME",
        sku="SKU-1",
        reason="listeria",
        lot_codes=["LOT-1"],
    )
    return ids, opened


def recovery_base(number: str) -> tuple[str, dict[str, Any]]:
    return number, {
        "customer_code": "ACME",
        "order_reference": "ORD-1",
        "lot_code": "LOT-1",
    }


def test_recall_hostile_input_types_are_typed(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    # A bare string is not a list of lot codes; it must not be read
    # character by character into a scope of one-letter lots.
    with pytest.raises(ValidationError):
        recall.open_recall(
            conn,
            customer_code="ACME",
            sku="SKU-1",
            reason="x",
            lot_codes="LOT-1",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        recall.open_recall(
            conn,
            customer_code="ACME",
            sku="SKU-1",
            reason="x",
            lot_codes=[123],  # type: ignore[list-item]
        )
    with pytest.raises(ValidationError):
        recall.open_recall(
            conn,
            customer_code="ACME",
            sku="SKU-1",
            reason="x",
            expiry_from=None,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        recall.open_recall(conn, customer_code="ACME", sku="SKU-1", reason=5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        recall.open_recall(
            conn,
            customer_code="ACME",
            sku="SKU-1",
            reason="x",
            severity=5,  # type: ignore[arg-type]
        )
    opened = recall.open_recall(
        conn, customer_code="ACME", sku="SKU-1", reason="x", lot_codes=["LOT-1"]
    )
    number, base = recovery_base(opened["number"])
    with pytest.raises(ValidationError):
        recall_recovery.record_recovery(
            conn,
            number,
            kind="returned",
            qty=1,
            reference=123,
            **base,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        recall_recovery.record_recovery(
            conn,
            number,
            kind="destroyed",
            qty=1,
            reason=123,
            **base,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        recall_recovery.close_recall(conn, number, write_off_reason=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        recall_recovery.cancel_recall(conn, number, reason=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        recall.list_recalls(conn, limit=10**12)
    with pytest.raises(ValidationError):
        recall.list_recalls(conn, status=5)  # type: ignore[arg-type]


def test_recall_rma_returned_units_capped_across_recalls(conn: sqlite3.Connection) -> None:
    ids, opened = seed_recall(conn)
    # An RMA expecting 10 units of the product: the same physical
    # returns cannot be counted again under a second recall.
    rma = conn.execute(
        "INSERT INTO return_authorizations (number, customer_id, status, reason, "
        "authorized_at, created_at, updated_at) VALUES "
        "('RMA-2026-0001', ?, 'received', 'recall', ?, ?, ?)",
        (ids["customer"], TS, TS, TS),
    ).lastrowid
    conn.execute(
        "INSERT INTO return_lines (return_id, product_id, expected_qty, received_qty) "
        "VALUES (?, ?, 10, 10)",
        (rma, ids["product"]),
    )
    conn.commit()
    number, base = recovery_base(opened["number"])
    recall_recovery.record_recovery(
        conn, number, kind="returned", qty=10, reference="RMA-2026-0001", **base
    )
    second = recall.open_recall(
        conn, customer_code="ACME", sku="SKU-1", reason="again", lot_codes=["LOT-1"]
    )
    number2, base2 = recovery_base(second["number"])
    with pytest.raises(ValidationError, match="RMA-2026-0001"):
        recall_recovery.record_recovery(
            conn, number2, kind="returned", qty=1, reference="RMA-2026-0001", **base2
        )


def test_recall_double_recovery_race_never_over_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "recall.db"
    conn = db_module.connect(path)
    _, opened = seed_recall(conn)
    conn.close()
    number, base = recovery_base(opened["number"])
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: recall_recovery.record_recovery(
                c, number, kind="destroyed", qty=20, reason="burned", **base
            ),
            lambda c: recall_recovery.record_recovery(
                c, number, kind="destroyed", qty=20, reason="burned", **base
            ),
        ],
    )
    assert_one_winner(outcomes, ValidationError)
    assert query(path, "SELECT destroyed_units FROM recall_exposures") == [(20,)]


def test_recall_recovery_on_cancelled_and_close_guards(conn: sqlite3.Connection) -> None:
    _, opened = seed_recall(conn)
    number, base = recovery_base(opened["number"])
    recall_recovery.cancel_recall(conn, number, reason="false alarm")
    with pytest.raises(StateError):
        recall_recovery.record_recovery(
            conn, number, kind="destroyed", qty=1, reason="burned", **base
        )
    with pytest.raises(StateError):
        recall.contain_recall(conn, number)
