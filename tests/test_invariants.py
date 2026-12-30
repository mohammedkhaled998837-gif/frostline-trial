"""Property-style invariant tests over seeded random operation sequences.

Example-based tests prove the paths their author thought of. These
tests drive long pseudo-random sequences of real service operations
(receive, move, adjust, reserve, damage, count, order, pick, ship)
from fixed seeds and assert the invariants that must hold after
*every* step, including steps the service refuses with a typed
error:

- the movement ledger always reconciles with stock positions;
- reserved never exceeds on-hand, quantities never go negative,
  and capacitated locations never overfill;
- FEFO plans draw earliest-expiry first, undated last, and never
  touch expired or quarantined lots;
- storage accrual equals an independent day-by-day simulation of
  the movement ledger;
- credit applications never exceed the note or the invoice.

The generators are hand-written ``random.Random`` sequences with
deterministic seeds — no property-testing dependency — so a failure
reproduces exactly from the seed in the test name.
"""

from __future__ import annotations

import contextlib
import random
import sqlite3
from datetime import date, timedelta

import pytest

from frostline import (
    billing,
    billing_extras,
    billing_extras_apply,
    billing_invoices,
    catalog,
    catalog_products,
    chambers,
    counts,
    counts_damage,
    inventory,
    inventory_lots,
    inventory_queries,
    locations,
    orders,
    orders_fulfilment,
    orders_shipping,
)
from frostline.errors import FrostlineError

LOCATIONS = ["A-01-1", "A-01-2", "A-02-1"]
CAPACITY = 400


def build_warehouse(conn: sqlite3.Connection) -> None:
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    # The operator states each slot kind; putaway never guesses it.
    for code in LOCATIONS:
        locations.create_location(
            conn, chamber_code="FZ-01", code=code, kind="pallet", capacity_units=CAPACITY
        )
    locations.create_location(
        conn, chamber_code="FZ-01", code="Q-01", kind="quarantine", capacity_units=200
    )
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    # Allowed chamber kinds come from the product specification; a
    # product whose kinds were never stated is refused at putaway.
    catalog_products.create_product(
        conn,
        customer_code="ACME",
        sku="PEAS-1KG",
        name="Frozen peas 1 kg",
        temp_class="frozen",
        allowed_chamber_kinds=["freezer"],
    )


def assert_stock_invariants(conn: sqlite3.Connection) -> None:
    result = inventory_queries.verify_inventory(conn)
    assert result["ok"], f"ledger drift: {result['drifted']}"
    bad = conn.execute(
        "SELECT COUNT(*) AS n FROM stock WHERE qty_units < 0 "
        "OR reserved_units < 0 OR reserved_units > qty_units"
    ).fetchone()["n"]
    assert bad == 0
    overfilled = conn.execute(
        "SELECT loc.code FROM locations loc JOIN stock s ON s.location_id = loc.id "
        "WHERE loc.capacity_units > 0 GROUP BY loc.id "
        "HAVING SUM(s.qty_units) > loc.capacity_units"
    ).fetchall()
    assert overfilled == []


def stock_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.lot_id, loc.code AS location_code, s.qty_units, s.reserved_units "
        "FROM stock s JOIN locations loc ON loc.id = s.location_id "
        "WHERE s.qty_units > 0"
    ).fetchall()


def _op_on_row(conn: sqlite3.Connection, rng: random.Random, op: str) -> None:
    """One random stock operation against an existing stock row."""
    rows = stock_rows(conn)
    if not rows:
        return
    row = rng.choice(rows)
    lot_id = int(row["lot_id"])
    location_code = str(row["location_code"])
    if op == "move":
        inventory.move_stock(
            conn,
            lot_id=lot_id,
            from_location_code=location_code,
            to_location_code=rng.choice(LOCATIONS),
            qty=rng.randint(1, 20),
        )
    elif op == "adjust":
        inventory.adjust_stock(
            conn,
            lot_id=lot_id,
            location_code=location_code,
            delta=rng.randint(-10, 10) or 1,
            reason="invariant probe",
        )
    elif op == "remove":
        inventory.remove_stock(
            conn,
            lot_id=lot_id,
            location_code=location_code,
            qty=rng.randint(1, 15),
            kind="dispose",
        )
    elif op == "reserve":
        inventory.reserve_units(
            conn, lot_id=lot_id, location_code=location_code, qty=rng.randint(1, 15)
        )
    elif op == "release":
        inventory.release_units(
            conn, lot_id=lot_id, location_code=location_code, qty=rng.randint(1, 15)
        )
    elif op == "damage":
        counts_damage.report_damage(
            conn,
            lot_reference=lot_id,
            location_code=location_code,
            qty=rng.randint(1, 8),
            reason="invariant probe",
            disposition="quarantine",
            quarantine_location_code="Q-01",
        )


def _op_count(conn: sqlite3.Connection, rng: random.Random) -> None:
    location_code = rng.choice(LOCATIONS)
    count = counts.start_count(conn, location_code=location_code, counted_by="probe")
    count_id = int(count["id"])
    try:
        for row in stock_rows(conn):
            if row["location_code"] == location_code:
                counted = max(0, int(row["qty_units"]) + rng.randint(-3, 3))
                counts.record_count_line(
                    conn, count_id, lot_reference=int(row["lot_id"]), counted_qty=counted
                )
        counts.complete_count(conn, count_id, allow_uncounted=True)
    except FrostlineError:
        counts.cancel_count(conn, count_id, note="probe refused")
        raise


def _op_order(conn: sqlite3.Connection, rng: random.Random, reference: str) -> None:
    orders.create_order(
        conn,
        customer_code="ACME",
        reference=reference,
        lines=[("PEAS-1KG", rng.randint(1, 40))],
    )
    try:
        orders.confirm_order(conn, reference)
    except FrostlineError:
        orders_shipping.cancel_order(conn, reference, reason="probe")
        raise
    for allocation in orders_fulfilment.pick_list(conn, reference):
        orders_fulfilment.pick_allocation(
            conn, reference, allocation_id=int(allocation["allocation_id"])
        )
    orders_shipping.pack_order(conn, reference)
    orders_shipping.ship_order(conn, reference, carrier="ColdHaul")


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_random_operations_keep_ledger_reconciled(conn: sqlite3.Connection, seed: int) -> None:
    rng = random.Random(seed)
    build_warehouse(conn)
    lot_ids: list[int] = []
    for index in range(4):
        lot = inventory_lots.create_lot(
            conn,
            customer_code="ACME",
            sku="PEAS-1KG",
            lot_code=f"LOT-{index}",
            expiry_date=f"2027-0{index + 1}-15",
        )
        lot_id = int(lot["id"])
        lot_ids.append(lot_id)
        inventory.add_stock(
            conn, lot_id=lot_id, location_code=LOCATIONS[index % len(LOCATIONS)], qty=60
        )
    assert_stock_invariants(conn)

    order_seq = 0
    for _step in range(120):
        op = rng.choice(
            ["add", "move", "adjust", "remove", "reserve", "release", "damage", "count", "order"]
        )
        try:
            if op == "add":
                inventory.add_stock(
                    conn,
                    lot_id=rng.choice(lot_ids),
                    location_code=rng.choice(LOCATIONS),
                    qty=rng.randint(1, 30),
                )
            elif op == "count":
                _op_count(conn, rng)
            elif op == "order":
                order_seq += 1
                _op_order(conn, rng, f"ORD-{seed}-{order_seq}")
            else:
                _op_on_row(conn, rng, op)
        except FrostlineError:
            # A refused operation must leave the warehouse exactly as
            # consistent as a successful one.
            pass
        assert_stock_invariants(conn)


@pytest.mark.parametrize("seed", [3, 11, 99])
def test_fefo_plan_order_and_eligibility(conn: sqlite3.Connection, seed: int) -> None:
    rng = random.Random(seed)
    build_warehouse(conn)
    today = date(2026, 12, 26)
    # (expiry, status, qty) per lot; the test computes eligibility
    # itself rather than trusting the planner's filters.
    seeded: list[tuple[int, str, int, bool]] = []
    for index in range(8):
        expiry_offset = rng.choice([-10, -1, 0, 5, 30, 90, 200, None])
        expiry = (
            "" if expiry_offset is None else (today + timedelta(days=expiry_offset)).isoformat()
        )
        status = rng.choice(["available", "available", "available", "quarantine"])
        qty = rng.randint(5, 50)
        lot = inventory_lots.create_lot(
            conn,
            customer_code="ACME",
            sku="PEAS-1KG",
            lot_code=f"LOT-{index}",
            expiry_date=expiry,
            received_at="2026-01-01",
            status=status,
        )
        inventory.add_stock(
            conn,
            lot_id=int(lot["id"]),
            location_code=LOCATIONS[index % len(LOCATIONS)],
            qty=qty,
        )
        eligible = status == "available" and (not expiry or expiry >= today.isoformat())
        seeded.append((int(lot["id"]), expiry, qty, eligible))

    eligible_lots = [lot for lot in seeded if lot[3]]
    # FEFO order: dated lots by expiry, undated last.
    eligible_lots.sort(key=lambda lot: (lot[1] == "", lot[1]))
    total_eligible = sum(lot[2] for lot in eligible_lots)

    for request in [1, 17, total_eligible, total_eligible + 25]:
        if request <= 0:
            continue
        plan = inventory_queries.plan_fefo(
            conn,
            customer_code="ACME",
            sku="PEAS-1KG",
            qty=request,
            today=today,
            allow_partial=True,
        )
        lines = plan["lines"]
        assert sum(int(line["qty_units"]) for line in lines) == min(request, total_eligible)
        # Lines follow FEFO order and are greedy: each eligible lot
        # is exhausted before the next is touched.
        expected: list[tuple[int, int]] = []
        remaining = request
        for seeded_lot in eligible_lots:
            if remaining <= 0:
                break
            take = min(remaining, seeded_lot[2])
            expected.append((seeded_lot[0], take))
            remaining -= take
        assert [(int(line["lot_id"]), int(line["qty_units"])) for line in lines] == expected


def test_storage_accrual_matches_independent_ledger_simulation(
    conn: sqlite3.Connection,
) -> None:
    build_warehouse(conn)
    billing.create_rate_card(
        conn,
        name="Acme",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        # The contract states no minimum charge per invoice.
        min_charge_cents=0,
        tax_rate_bps=1000,
    )
    lot = inventory_lots.create_lot(
        conn, customer_code="ACME", sku="PEAS-1KG", lot_code="LOT-1", expiry_date="2027-06-30"
    )
    lot_id = int(lot["id"])
    location_id = int(
        conn.execute("SELECT id FROM locations WHERE code = 'A-01-1'").fetchone()["id"]
    )
    # A hand-built movement history across the period boundary:
    # (day, kind, signed qty). Ship rows carry no location and are
    # excluded from accrual because units leave storage at pick.
    history = [
        ("2026-11-28", "receive", 100),
        ("2026-12-03", "pick", -30),
        ("2026-12-03", "ship", -30),
        ("2026-12-10", "receive", 50),
        ("2026-12-10", "damage", -5),
        ("2026-12-20", "adjust", -15),
        ("2027-01-05", "pick", -10),
    ]
    for day, kind, qty in history:
        conn.execute(
            "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
            "qty_units, reference, actor, note, created_at) VALUES (?, ?, ?, ?, ?, '', "
            "'probe', '', ?)",
            (
                kind,
                lot_id,
                None if qty > 0 or kind == "ship" else location_id,
                location_id if qty > 0 else None,
                qty,
                f"{day}T12:00:00Z",
            ),
        )
    conn.commit()

    period_start, period_end = date(2026, 12, 1), date(2026, 12, 31)
    # Independent simulation: end-of-day balance, ship excluded.
    balance = sum(qty for day, kind, qty in history if kind != "ship" and day < "2026-12-01")
    expected_unit_days = 0
    cursor = period_start
    while cursor <= period_end:
        balance += sum(
            qty
            for movement_day, kind, qty in history
            if kind != "ship" and movement_day == cursor.isoformat()
        )
        expected_unit_days += balance
        cursor += timedelta(days=1)

    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-12-01", period_end="2026-12-31"
    )
    lines = {str(line["kind"]): line for line in preview["lines"]}
    assert lines["storage"]["qty_units"] == expected_unit_days
    assert lines["storage"]["amount_cents"] == expected_unit_days * 10
    # Handling: 50 received, 30 picked inside the period; the
    # November receipt and January pick are outside it.
    assert lines["receiving"]["qty_units"] == 50
    assert lines["picking"]["qty_units"] == 30
    subtotal = sum(int(line["amount_cents"]) for line in preview["lines"])
    assert preview["subtotal_cents"] == subtotal
    assert preview["total_cents"] == subtotal + int(preview["tax_cents"])


@pytest.mark.parametrize("seed", [5, 13])
def test_credit_application_never_exceeds_note_or_invoice(
    conn: sqlite3.Connection, seed: int
) -> None:
    rng = random.Random(seed)
    build_warehouse(conn)
    billing.create_rate_card(
        conn,
        name="Acme",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        # The contract charges storage and receiving only: no
        # picking or shipping fee and no minimum charge.
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=0,
        tax_rate_bps=0,
    )
    lot = inventory_lots.create_lot(
        conn, customer_code="ACME", sku="PEAS-1KG", lot_code="LOT-1", expiry_date="2027-06-30"
    )
    inventory.add_stock(conn, lot_id=int(lot["id"]), location_code="A-01-1", qty=200)

    invoices: list[str] = []
    for month in ["2026-01", "2026-02", "2026-03"]:
        _year, month_number = (int(part) for part in month.split("-"))
        end_day = 28 if month_number == 2 else 31
        invoice = billing_invoices.generate_invoice(
            conn,
            customer_code="ACME",
            period_start=f"{month}-01",
            period_end=f"{month}-{end_day:02d}",
            force=True,
        )
        number = str(invoice["number"])
        billing_invoices.issue_invoice(conn, number)
        invoices.append(number)

    for _step in range(30):
        source = rng.choice(invoices)
        source_total = int(billing_invoices.get_invoice(conn, source)["total_cents"])
        try:
            note = billing_extras.issue_credit_note(
                conn,
                source,
                reason="invariant probe",
                amount_cents=rng.randint(1, max(1, source_total)),
            )
        except FrostlineError:
            continue
        note_number = str(note["number"])
        note_amount = int(note["amount_cents"])
        for _apply_step in range(4):
            target = rng.choice(invoices)
            with contextlib.suppress(FrostlineError):
                billing_extras_apply.apply_credit(
                    conn,
                    note_number,
                    target,
                    amount_cents=rng.randint(1, note_amount + 500),
                )
            # After every attempt, successful or refused: applied +
            # refunded never exceeds the note, and no invoice is
            # ever overpaid.
            row = conn.execute(
                "SELECT amount_cents, applied_cents, refunded_cents "
                "FROM credit_notes WHERE number = ?",
                (note_number,),
            ).fetchone()
            assert int(row["applied_cents"]) + int(row["refunded_cents"]) <= int(
                row["amount_cents"]
            )
            for number in invoices:
                invoice = billing_invoices.get_invoice(conn, number)
                assert int(invoice["paid_cents"]) <= int(invoice["total_cents"])
                assert int(invoice["balance_cents"]) >= 0
