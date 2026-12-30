"""Round-9 adversarial review: contracts, detention billing, tax.

Each test pins a defect proven against the round-9 code (hostile
input types crashing untyped, arithmetic with no plausible cap, a
prorated preview that ignored contract tiers) or a race/lifecycle
guard that already held and must keep holding.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    billing,
    billing_extras_runs,
    billing_invoices,
    contracts,
    contracts_reports,
    detention_billing,
    dock,
    tax,
    tax_reports,
)
from frostline import db as db_module
from frostline.errors import ConflictError, FrostlineError, StateError, ValidationError
from frostline.validation import actor_name, optional_text, require_choice, require_code
from helpers import seed_customer
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

NOW = "2026-01-01T00:00:00Z"
DECEMBER = {"period_start": "2026-12-01", "period_end": "2026-12-31"}


def seed_activity(conn: sqlite3.Connection, code: str = "ACME") -> int:
    """100 units received Jan 1, still stored: Jan unit-days 3100."""
    customer_id = seed_customer(conn, code, now=NOW)
    product = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    lot = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (int(product.lastrowid or 0), NOW),
    )
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 100, '2026-01-01T08:00:00Z')",
        (int(lot.lastrowid or 0),),
    )
    conn.commit()
    return customer_id


def make_card(conn: sqlite3.Connection) -> dict[str, Any]:
    return billing.create_rate_card(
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


def make_contract(conn: sqlite3.Connection, **overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "customer_code": "ACME",
        "valid_from": "2026-01-01",
        "valid_to": "2026-12-31",
        "committed_units_per_month": 100,
        "shortfall_fee_bps": 5000,
    }
    params.update(overrides)
    return contracts.create_contract(conn, **params)


def detained(conn: sqlite3.Connection, *, assign_to: str | None = "ACME") -> str:
    """Completed appointment, 35 detention minutes at 85c = 2975c."""
    appointment = dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="ship",
        window_start="2026-12-20T08:00:00Z",
        window_end="2026-12-20T10:00:00Z",
        detention_rate_cents_per_minute=85,
    )
    number = str(appointment["number"])
    dock.check_in(conn, number, arrived_at="2026-12-20T08:05:00Z")
    dock.complete(conn, number, departed_at="2026-12-20T10:35:00Z")
    if assign_to is not None:
        detention_billing.assign_detention_customer(
            conn, appointment_number=number, customer_code=assign_to
        )
    return number


def seed_dock(conn: sqlite3.Connection) -> None:
    dock.create_door(conn, code="DOCK-1", kind="both")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")


# -- validation boundary (actor_name and friends) ---------------------


def test_actor_name_rejects_non_strings() -> None:
    assert actor_name(None) == "operator"
    assert actor_name("  sam ") == "sam"
    for hostile in (123, True, ["sam"], {"name": "sam"}):
        with pytest.raises(ValidationError):
            actor_name(hostile)  # type: ignore[arg-type]


def test_text_helpers_reject_non_strings() -> None:
    with pytest.raises(ValidationError):
        optional_text(123, field="note")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        require_code(123, field="code")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        require_choice(123, ("a", "b"), field="status")  # type: ignore[arg-type]


def test_hostile_actor_never_reaches_audit(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    with pytest.raises(ValidationError):
        make_contract(conn, actor=123)
    assert conn.execute("SELECT COUNT(*) FROM customer_contracts").fetchone()[0] == 0


# -- contracts: hostile inputs and arithmetic caps --------------------


def test_contract_hostile_inputs_are_typed(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    number = str(contract["number"])
    with pytest.raises(ValidationError):
        make_contract(conn, valid_from=20260101, valid_to="2027-12-31")
    with pytest.raises(ValidationError):
        make_contract(conn, sla_reference=123, valid_from="2027-01-01", valid_to="2027-12-31")
    with pytest.raises(ValidationError):
        contracts.update_draft(conn, number, valid_from=20260201)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contracts.update_draft(conn, number, valid_from="")
    with pytest.raises(ValidationError):
        contracts.terminate_contract(conn, number, reason=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contracts.expire_contract(conn, number, on_date=20270101)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contracts.list_contracts(conn, status=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contracts_reports.shortfall_report(conn, number, month=202601)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contracts_reports.contracts_summary(conn, on_date=20261201)  # type: ignore[arg-type]


def test_contract_arithmetic_caps(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    with pytest.raises(ValidationError):
        make_contract(conn, committed_units_per_month=10**15)
    contract = make_contract(conn)
    with pytest.raises(ValidationError):
        contracts.add_tier(
            conn,
            contract["number"],
            min_unit_days=10**15,
            storage_cents_per_unit_day=8,
        )
    with pytest.raises(ValidationError):
        contracts.add_tier(
            conn,
            contract["number"],
            min_unit_days=100,
            storage_cents_per_unit_day=10**15,
        )
    with pytest.raises(ValidationError):
        contracts.update_draft(conn, contract["number"], committed_units_per_month=10**15)


def test_contract_summary_at_calendar_end(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    summary = contracts_reports.contracts_summary(conn, on_date="9999-12-31")
    assert summary["on_date"] == "9999-12-31"
    assert summary["expiring"] == []


def test_prorated_preview_applies_contract_tier(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=2000, storage_cents_per_unit_day=8)
    contracts.activate_contract(conn, contract["number"])
    plain = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    prorated = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # No mid-period card change: prorated must price like plain,
    # contract tier included (3100 unit-days at 8c, not the card 10c).
    assert prorated["subtotal_cents"] == plain["subtotal_cents"]
    assert prorated["total_cents"] == plain["total_cents"]
    assert prorated["contract_number"] == contract["number"]
    invoice = billing_extras_runs.generate_invoice_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert invoice["total_cents"] == plain["total_cents"]


# -- detention: hostile inputs and claim discipline -------------------


def test_detention_hostile_inputs_are_typed(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    seed_dock(conn)
    make_card(conn)
    number = detained(conn, assign_to=None)
    with pytest.raises(ValidationError):
        detention_billing.assign_detention_customer(
            conn,
            appointment_number=number,
            customer_code="ACME",
            note=123,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        detention_billing.release_detention_appointments(
            conn,
            invoice_number=123,
            reason="x",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        detention_billing.billed_detention(conn, include_released="yes")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        detention_billing.unbilled_detention(conn, as_of=20261226)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        detention_billing.preview_detention_billing(
            conn,
            customer_code="ACME",
            period_start=20261201,
            period_end="2026-12-31",  # type: ignore[arg-type]
        )


def test_detention_claim_rejects_malformed_refs(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    seed_dock(conn)
    make_card(conn)
    number = detained(conn)
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    refs = preview["detention_appointments"]
    assert refs and refs[0]["number"] == number
    with db_module.transaction(conn), pytest.raises(FrostlineError):
        detention_billing.claim_detention_appointments(
            conn,
            invoice_id=True,  # type: ignore[arg-type]
            invoice_number="INV-2026-0001",
            appointments=refs,
        )
    with db_module.transaction(conn), pytest.raises(FrostlineError):
        detention_billing.claim_detention_appointments(
            conn,
            invoice_id=1,
            invoice_number="INV-2026-0001",
            appointments=["not-a-dict"],  # type: ignore[list-item]
        )
    # The same appointment twice in one claim must not double-charge.
    with db_module.transaction(conn):
        invoice = conn.execute(
            "INSERT INTO invoices (customer_id, number, status, period_start, "
            "period_end, subtotal_cents, tax_cents, total_cents, paid_cents, "
            "created_at) VALUES (1, 'INV-2026-0001', 'draft', '2026-12-01', "
            "'2026-12-31', 2975, 298, 3273, 0, ?)",
            (NOW,),
        )
        with pytest.raises(ConflictError):
            detention_billing.claim_detention_appointments(
                conn,
                invoice_id=int(invoice.lastrowid or 0),
                invoice_number="INV-2026-0001",
                appointments=[refs[0], refs[0]],
                customer_id=1,
            )


# -- tax: hostile inputs and arithmetic caps --------------------------


def seed_tax(conn: sqlite3.Connection) -> int:
    customer_id = seed_activity(conn)
    make_card(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario")
    return customer_id


def test_tax_hostile_inputs_are_typed(conn: sqlite3.Connection) -> None:
    seed_tax(conn)
    with pytest.raises(ValidationError):
        tax.create_jurisdiction(conn, code=123, name="Nowhere")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        tax.create_jurisdiction(conn, code="XX", name=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        tax.create_rule(
            conn,
            jurisdiction_code="CA-ON",
            charge_kind=123,  # type: ignore[arg-type]
            rate_bps=100,
            valid_from="2026-01-01",
        )
    with pytest.raises(ValidationError):
        tax.create_rule(
            conn,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=100,
            valid_from=20260101,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        tax.create_rule(
            conn,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=100,
            valid_from="2026-01-01",
            valid_to=20261231,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        tax.set_profile(
            conn,
            customer_code="ACME",
            jurisdiction_code="CA-ON",
            exempt=True,
            exemption_certificate=123,  # type: ignore[arg-type]
            exemption_expires_on="2027-01-01",
        )
    with pytest.raises(ValidationError):
        tax.set_profile(
            conn,
            customer_code="ACME",
            jurisdiction_code="CA-ON",
            exempt=True,
            exemption_certificate="EX-1",
            exemption_expires_on=20270101,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        tax_reports.tax_report(conn, period_start=20260101, period_end="2026-01-31")  # type: ignore[arg-type]


def test_tax_rule_id_bool_is_not_rule_one(conn: sqlite3.Connection) -> None:
    seed_tax(conn)
    rule = tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    assert int(rule["id"]) == 1
    with pytest.raises(ValidationError):
        tax.get_rule(conn, True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        tax.retire_rule(conn, True)  # type: ignore[arg-type]
    assert tax.get_rule(conn, 1)["status"] == "active"


def test_compute_tax_hostile_lines_are_typed(conn: sqlite3.Connection) -> None:
    customer_id = seed_tax(conn)
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    base: dict[str, Any] = {
        "customer_id": customer_id,
        "on_date": date(2026, 1, 10),
        "fallback_bps": 1000,
    }
    with pytest.raises(ValidationError):
        tax.compute_tax(conn, lines=[{"kind": "storage", "amount_cents": True}], **base)
    with pytest.raises(ValidationError):
        tax.compute_tax(conn, lines=[{"kind": "storage", "amount_cents": "100"}], **base)
    with pytest.raises(ValidationError):
        tax.compute_tax(conn, lines=[{"kind": 123, "amount_cents": 100}], **base)
    with pytest.raises(ValidationError):
        tax.compute_tax(
            conn,
            lines=[{"kind": "storage", "amount_cents": 10**15}],
            **base,
        )
    with pytest.raises(ValidationError):
        tax.compute_tax(
            conn,
            customer_id=True,  # type: ignore[arg-type]
            lines=[{"kind": "storage", "amount_cents": 100}],
            on_date=date(2026, 1, 10),
            fallback_bps=1000,
        )
    with pytest.raises(ValidationError):
        tax.compute_tax(
            conn,
            lines=[{"kind": "storage", "amount_cents": 100}],
            **{**base, "fallback_bps": 10**9},
        )


# -- races that must keep holding -------------------------------------


def _file_db(tmp_path: Path) -> Path:
    path = tmp_path / "race.db"
    conn = db_module.connect(path)
    try:
        seed_customer(conn, "ACME", now=NOW)
    finally:
        conn.close()
    return path


def test_contract_overlap_race_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [make_contract, make_contract],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM customer_contracts")[0][0] == 1


def test_tax_rule_overlap_race_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file_db(tmp_path)
    conn = db_module.connect(path)
    try:
        tax.create_jurisdiction(conn, code="CA-ON", name="Ontario")
    finally:
        conn.close()
    sync_at_transaction(monkeypatch)

    def add_rule(c: sqlite3.Connection) -> dict[str, Any]:
        return tax.create_rule(
            c,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=1300,
            valid_from="2026-01-01",
        )

    outcomes = race(path, [add_rule, add_rule])
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM tax_rules WHERE status = 'active'")[0][0] == 1


def test_detention_double_generate_charges_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _file_db(tmp_path)
    conn = db_module.connect(path)
    try:
        seed_dock(conn)
        make_card(conn)
        detained(conn)
    finally:
        conn.close()
    sync_at_transaction(monkeypatch)

    def generate(c: sqlite3.Connection) -> dict[str, Any]:
        return billing_invoices.generate_invoice(c, customer_code="ACME", force=True, **DECEMBER)

    outcomes = race(path, [generate, generate])
    errors = [o for o in outcomes if isinstance(o, BaseException)]
    assert not errors, outcomes
    links = query(
        path,
        "SELECT COUNT(*) FROM dock_detention_billing WHERE released_at = ''",
    )
    assert links[0][0] == 1
    charged = query(
        path,
        "SELECT COALESCE(SUM(amount_cents), 0) FROM invoice_lines WHERE kind = 'detention'",
    )
    assert charged[0][0] == 2975


def test_active_contract_terms_stay_immutable(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=100, storage_cents_per_unit_day=8)
    contracts.activate_contract(conn, contract["number"])
    with pytest.raises(StateError):
        contracts.remove_tier(conn, contract["number"], min_unit_days=100)
    with pytest.raises(StateError):
        contracts.update_draft(conn, contract["number"], valid_to="2027-12-31")
