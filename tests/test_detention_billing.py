"""Service tests for billing dock detention charges.

The standard appointment: window 08:00-10:00 UTC, truck departs
10:35 at 85 cents per minute, so detention is exactly
35 * 85 = 2975 cents. The standard card taxes at 1000 bps (10%),
so a detention-only invoice totals 2975 + 298 = 3273 cents
(297.5 rounds half-up).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import billing, billing_extras_runs, billing_invoices, detention_billing, dock
from frostline.billing_invoice_store import persist_draft_invoice
from frostline.detention_billing_schema import (
    apply_detention_billing_schema,
    require_detention_billing_schema,
)
from frostline.errors import ConflictError, DatabaseError, NotFoundError, StateError
from helpers import seed_customer

DECEMBER = {"period_start": "2026-12-01", "period_end": "2026-12-31"}
CHARGE = 2975


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> Iterator[dict[str, int]]:
    apply_detention_billing_schema(conn)
    acme_id = seed_customer(conn, "ACME")
    beta_id = seed_customer(conn, "BETA")
    dock.create_door(conn, code="DOCK-1", kind="both")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=1000,
    )
    yield {"acme_id": acme_id, "beta_id": beta_id}


def detained(
    conn: sqlite3.Connection,
    *,
    day: str = "2026-12-20",
    departed: str = "10:35:00",
    rate: int = 85,
    reference_kind: str = "",
    reference_code: str = "",
    door: str = "DOCK-1",
) -> str:
    """One completed appointment with settled detention; returns number."""
    appointment = dock.book_appointment(
        conn,
        door_code=door,
        carrier_code="FASTHAUL",
        kind="ship",
        window_start=f"{day}T08:00:00Z",
        window_end=f"{day}T10:00:00Z",
        reference_kind=reference_kind,
        reference_code=reference_code,
        detention_rate_cents_per_minute=rate,
    )
    number = str(appointment["number"])
    dock.check_in(conn, number, arrived_at=f"{day}T08:05:00Z")
    dock.complete(conn, number, departed_at=f"{day}T{departed}Z")
    return number


def seed_order(conn: sqlite3.Connection, customer_id: int, reference: str) -> None:
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) "
        "VALUES (?, ?, 'shipped', '2026-12-19T00:00:00Z')",
        (customer_id, reference),
    )
    conn.commit()


def test_missing_tables_are_typed_and_billing_still_works(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    detained(conn)
    conn.execute("DROP TABLE dock_detention_billing")
    conn.execute("DROP TABLE dock_detention_assignments")
    conn.commit()
    with pytest.raises(DatabaseError):
        require_detention_billing_schema(conn)
    with pytest.raises(DatabaseError):
        detention_billing.unbilled_detention(conn)
    # Storage billing on a pre-migration database must not break:
    # the preview simply carries no detention lines yet.
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["detention_appointments"] == []
    assert preview["detention_cents"] == 0
    apply_detention_billing_schema(conn)
    apply_detention_billing_schema(conn)  # idempotent


def test_unassigned_detention_is_reported_never_billed(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = detained(conn)
    preview = detention_billing.preview_detention_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["appointment_count"] == 0
    assert preview["unassigned_count"] == 1
    assert preview["unassigned_cents"] == CHARGE
    report = detention_billing.unbilled_detention(conn, as_of="2026-12-26")
    assert report["appointment_count"] == 0
    assert report["unassigned_count"] == 1
    assert report["unassigned"][0]["number"] == number
    assert report["unassigned"][0]["charge_cents"] == CHARGE
    assert report["unassigned"][0]["age_days"] == 6
    # A billing preview for anyone prices none of it.
    charges = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert charges["detention_cents"] == 0
    assert charges["lines"] == []


def test_payer_derived_from_order_reference(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    seed_order(conn, seeded["acme_id"], "ORD-1001")
    number = detained(conn, reference_kind="order", reference_code="ORD-1001")
    preview = detention_billing.preview_detention_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["appointment_count"] == 1
    assert preview["total_cents"] == CHARGE
    assert preview["appointments"][0]["number"] == number
    assert preview["appointments"][0]["detention_minutes"] == 35
    assert preview["lines"][0]["kind"] == "detention"
    assert preview["lines"][0]["qty_units"] == 35
    assert preview["lines"][0]["unit_cents"] == 85
    # The other customer sees nothing.
    other = detention_billing.preview_detention_billing(conn, customer_code="BETA", **DECEMBER)
    assert other["appointment_count"] == 0
    report = detention_billing.unbilled_detention(conn, customer_code="ACME")
    assert report["appointments"][0]["payer_source"] == "order"


def test_assignment_overrides_reference_and_bills_once(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    seed_order(conn, seeded["acme_id"], "ORD-1001")
    number = detained(conn, reference_kind="order", reference_code="ORD-1001")
    assigned = detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="BETA", note="contract terms"
    )
    assert assigned["customer_code"] == "BETA"
    assert assigned["detention_cents"] == CHARGE

    invoice = billing_invoices.generate_invoice(conn, customer_code="BETA", **DECEMBER)
    assert invoice["subtotal_cents"] == CHARGE
    assert invoice["total_cents"] == 3273
    lines = conn.execute(
        "SELECT kind, qty_units, unit_cents, amount_cents FROM invoice_lines "
        "WHERE invoice_id = (SELECT id FROM invoices WHERE number = ?)",
        (invoice["number"],),
    ).fetchall()
    assert [(r["kind"], r["qty_units"], r["unit_cents"], r["amount_cents"]) for r in lines] == [
        ("detention", 35, 85, CHARGE)
    ]
    billed = detention_billing.billed_detention(conn, customer_code="BETA")
    assert len(billed) == 1
    assert billed[0]["appointment_number"] == number
    assert billed[0]["active"] is True
    # Charged once: no longer billable to anyone, payer locked.
    assert detention_billing.unbilled_detention(conn)["appointment_count"] == 0
    with pytest.raises(StateError):
        detention_billing.assign_detention_customer(
            conn, appointment_number=number, customer_code="ACME"
        )
    with pytest.raises(StateError):
        detention_billing.release_detention_appointments(
            conn, invoice_number=str(invoice["number"])
        )


def test_void_releases_for_rebilling(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    number = detained(conn)
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    first = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    billing_invoices.void_invoice(conn, str(first["number"]))
    # Billable again even before explicit release...
    preview = detention_billing.preview_detention_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["appointment_count"] == 1
    # ...and explicit release records the cleanup.
    released = detention_billing.release_detention_appointments(
        conn, invoice_number=str(first["number"]), reason="wrong period"
    )
    assert released["released_appointments"] == [number]
    assert released["total_cents"] == CHARGE
    second = billing_invoices.generate_invoice(conn, customer_code="ACME", force=True, **DECEMBER)
    assert second["total_cents"] == 3273
    history = detention_billing.billed_detention(conn, include_released=True)
    assert [row["active"] for row in history] == [True, False]
    assert detention_billing.unbilled_detention(conn)["appointment_count"] == 0


def test_prorated_preview_includes_detention(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = detained(conn)
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    preview = billing_extras_runs.preview_charges_prorated(conn, customer_code="ACME", **DECEMBER)
    assert preview["detention_cents"] == CHARGE
    assert preview["subtotal_cents"] == CHARGE
    assert preview["total_cents"] == 3273


def test_zero_detention_never_bills(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    on_time = detained(conn, departed="09:55:00")
    detention_billing.assign_detention_customer(
        conn, appointment_number=on_time, customer_code="ACME"
    )
    dock.create_door(conn, code="DOCK-2", kind="both")
    free = detained(conn, day="2026-12-21", rate=0, door="DOCK-2")
    detention_billing.assign_detention_customer(conn, appointment_number=free, customer_code="ACME")
    preview = detention_billing.preview_detention_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["appointment_count"] == 0
    assert detention_billing.unbilled_detention(conn)["unassigned_count"] == 0


def test_claim_refuses_wrong_customer_and_stale_charge(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = detained(conn)
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["detention_cents"] == CHARGE  # preview itself was honest
    # Reassign after preview, then persist the stale ACME preview:
    # the claim re-derives the payer under the write lock and
    # refuses, rolling the whole draft back.
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="BETA"
    )
    with pytest.raises(ConflictError):
        persist_draft_invoice(
            conn,
            customer=billing.get_customer(conn, "ACME"),
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    # Nothing persisted from the refused generation.
    assert conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"] == 0
    invoice = billing_invoices.generate_invoice(conn, customer_code="BETA", **DECEMBER)
    assert invoice["total_cents"] == 3273


def test_assign_unknown_appointment_or_customer(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    with pytest.raises(NotFoundError):
        detention_billing.assign_detention_customer(
            conn, appointment_number="APT-2026-9999", customer_code="ACME"
        )
    number = detained(conn)
    with pytest.raises(NotFoundError):
        detention_billing.assign_detention_customer(
            conn, appointment_number=number, customer_code="NOPE"
        )
