import sqlite3

import pytest

from frostline import catalog
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from helpers import seed_chamber, seed_location, seed_lot, seed_stock_row

NOW = "2026-12-26T00:00:00Z"


def seed_chamber_and_location(conn: sqlite3.Connection) -> int:
    chamber_id = seed_chamber(conn, name="Freezer")
    return seed_location(conn, chamber_id)


def seed_stock(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    location_id: int,
    lot_code: str,
    expiry: str,
    qty: int,
    reserved: int = 0,
) -> None:
    lot_id = seed_lot(conn, product_id, lot_code, expiry_date=expiry)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved)


# ---------------------------------------------------------------------------
# Temperature-class suggestion table (labelled, never enforced alone)
# ---------------------------------------------------------------------------


def test_temperature_class_compatibility_table() -> None:
    assert catalog.chamber_kinds_for("frozen") == ("freezer", "blast")
    assert catalog.chamber_kinds_for("chilled") == ("chiller",)
    assert catalog.chamber_kinds_for("ambient") == ("ambient", "chiller")
    assert catalog.is_compatible("frozen", "blast")
    assert not catalog.is_compatible("frozen", "chiller")
    assert not catalog.is_compatible("chilled", "freezer")
    assert not catalog.is_compatible("chilled", "ambient")
    assert not catalog.is_compatible("ambient", "freezer")


def test_require_compatible_message_names_the_fix() -> None:
    catalog.require_compatible("frozen", "freezer")
    with pytest.raises(ValidationError, match="suggestion is a chamber of kind: freezer, blast"):
        catalog.require_compatible("frozen", "chiller", context="putaway A-01-1")
    with pytest.raises(ValidationError):
        catalog.chamber_kinds_for("warm")
    with pytest.raises(ValidationError):
        catalog.is_compatible("frozen", "oven")


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------


def test_create_and_get_customer(conn: sqlite3.Connection) -> None:
    created = catalog.create_customer(
        conn,
        code="acme",
        name="Acme Foods",
        email="Ops@Acme.example",
        phone="+1 555 0100",
        billing_terms_days=14,
        credit_limit_cents=500_000,
        actor="sam",
    )
    assert created["code"] == "ACME"
    assert created["email"] == "ops@acme.example"
    assert created["credit_limit"] == "USD 5000.00"
    assert created["status"] == "active"
    assert catalog.get_customer(conn, "ACME")["id"] == created["id"]
    audit = conn.execute("SELECT * FROM audit_log WHERE entity = 'customer'").fetchall()
    assert [row["action"] for row in audit] == ["customer.create"]
    assert audit[0]["actor"] == "sam"


def test_create_customer_conflicts_and_validation(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    with pytest.raises(ConflictError, match="already exists"):
        catalog.create_customer(conn, code="acme", name="Acme Again", billing_terms_days=30)
    with pytest.raises(ValidationError):
        catalog.create_customer(conn, code="BETA", name="  ", billing_terms_days=30)
    with pytest.raises(ValidationError):
        catalog.create_customer(
            conn, code="BETA", name="Beta", email="not-an-email", billing_terms_days=30
        )
    with pytest.raises(ValidationError):
        catalog.create_customer(
            conn, code="BETA", name="Beta", credit_limit_cents=-1, billing_terms_days=30
        )
    with pytest.raises(NotFoundError, match="customer"):
        catalog.get_customer(conn, "NOPE")


def test_list_customers_search_and_status(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Dairy", billing_terms_days=30)
    catalog.create_customer(conn, code="GAMMA", name="Gamma Foods", billing_terms_days=30)
    catalog.set_customer_status(conn, "BETA", "suspended")
    assert [c["code"] for c in catalog.list_customers(conn)] == ["ACME", "BETA", "GAMMA"]
    assert [c["code"] for c in catalog.list_customers(conn, search="foods")] == [
        "ACME",
        "GAMMA",
    ]
    assert [c["code"] for c in catalog.list_customers(conn, status="suspended")] == ["BETA"]


def test_update_customer(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    updated = catalog.update_customer(
        conn, "acme", name="Acme Foods Ltd", credit_limit_cents=125_050, billing_terms_days=7
    )
    assert updated["name"] == "Acme Foods Ltd"
    assert updated["credit_limit"] == "USD 1250.50"
    assert updated["billing_terms_days"] == 7
    # A no-change update writes no audit entry.
    before = conn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
    catalog.update_customer(conn, "ACME", name="Acme Foods Ltd")
    after = conn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
    assert before == after


def test_customer_status_transitions(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    with pytest.raises(StateError, match="already active"):
        catalog.set_customer_status(conn, "ACME", "active")
    assert catalog.set_customer_status(conn, "ACME", "suspended")["status"] == "suspended"
    assert catalog.set_customer_status(conn, "ACME", "active")["status"] == "active"
    assert catalog.set_customer_status(conn, "ACME", "closed")["status"] == "closed"
    with pytest.raises(StateError, match="cannot be undone"):
        catalog.set_customer_status(conn, "ACME", "active")
    with pytest.raises(StateError, match="closed and cannot be updated"):
        catalog.update_customer(conn, "ACME", name="New Name")
    with pytest.raises(ValidationError):
        catalog.set_customer_status(conn, "ACME", "paused")


def test_customer_summary_aggregates(conn: sqlite3.Connection) -> None:
    location_id = seed_chamber_and_location(conn)
    customer = catalog.create_customer(
        conn, code="ACME", name="Acme Foods", credit_limit_cents=100_000, billing_terms_days=30
    )
    peas = catalog.create_product(
        conn, customer_code="ACME", sku="PEAS", name="Peas", temp_class="frozen"
    )
    corn = catalog.create_product(
        conn, customer_code="ACME", sku="CORN", name="Corn", temp_class="frozen"
    )
    catalog.set_product_status(conn, "ACME", "CORN", "discontinued")
    seed_stock(
        conn,
        product_id=int(peas["id"]),
        location_id=location_id,
        lot_code="L1",
        expiry="2027-01-01",
        qty=50,
        reserved=5,
    )
    seed_stock(
        conn,
        product_id=int(corn["id"]),
        location_id=location_id,
        lot_code="L2",
        expiry="2027-02-01",
        qty=20,
    )
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) "
        "VALUES (?, 'ORD-1', 'picking', ?), (?, 'ORD-2', 'shipped', ?), "
        "(?, 'ORD-3', 'draft', ?)",
        (customer["id"], NOW, customer["id"], NOW, customer["id"], NOW),
    )
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, total_cents, paid_cents, "
        "created_at) VALUES (?, 'INV-1', 'issued', 30000, 5000, ?), "
        "(?, 'INV-2', 'paid', 10000, 10000, ?), (?, 'INV-3', 'overdue', 7000, 0, ?)",
        (customer["id"], NOW, customer["id"], NOW, customer["id"], NOW),
    )
    conn.commit()

    summary = catalog.customer_summary(conn, "ACME")
    assert summary["product_count"] == 2
    assert summary["active_product_count"] == 1
    assert summary["stock_units"] == 70
    assert summary["reserved_units"] == 5
    assert summary["lot_count"] == 2
    assert summary["open_orders"] == 2
    assert summary["unpaid_invoice_count"] == 2
    assert summary["unpaid_cents"] == 32_000
    assert summary["unpaid"] == "USD 320.00"
    assert summary["credit_available_cents"] == 68_000


def test_customer_summary_without_credit_limit(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    summary = catalog.customer_summary(conn, "ACME")
    assert summary["credit_available_cents"] is None
    assert summary["stock_units"] == 0
    assert summary["unpaid_cents"] == 0


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------


def test_create_and_get_product(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    created = catalog.create_product(
        conn,
        customer_code="acme",
        sku="peas-10kg",
        name="Frozen peas 10kg",
        unit="Case",
        temp_class="frozen",
        allowed_chamber_kinds=["freezer", "blast"],
        shelf_life_days=365,
        weight_grams=10_000,
    )
    assert created["sku"] == "PEAS-10KG"
    assert created["customer_code"] == "ACME"
    assert created["unit"] == "case"
    assert created["allowed_chamber_kinds"] == ["freezer", "blast"]
    assert catalog.get_product(conn, "ACME", "peas-10kg")["id"] == created["id"]
    with pytest.raises(NotFoundError, match="product"):
        catalog.get_product(conn, "ACME", "NOPE")


def test_sku_unique_per_customer_not_globally(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Dairy", billing_terms_days=30)
    catalog.create_product(
        conn, customer_code="ACME", sku="SKU-100", name="Acme peas", temp_class="frozen"
    )
    other = catalog.create_product(
        conn, customer_code="BETA", sku="SKU-100", name="Beta cheese", temp_class="chilled"
    )
    assert other["customer_code"] == "BETA"
    with pytest.raises(ConflictError, match="already has a product"):
        catalog.create_product(
            conn, customer_code="ACME", sku="sku-100", name="Duplicate", temp_class="frozen"
        )


def test_create_product_guards(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.set_customer_status(conn, "ACME", "closed")
    with pytest.raises(StateError, match="closed"):
        catalog.create_product(conn, customer_code="ACME", sku="X", name="X", temp_class="frozen")
    with pytest.raises(NotFoundError, match="customer"):
        catalog.create_product(conn, customer_code="NOPE", sku="X", name="X", temp_class="frozen")


def test_create_product_validation(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    with pytest.raises(ValidationError):
        catalog.create_product(conn, customer_code="ACME", sku="X", name="X", temp_class="warm")
    with pytest.raises(ValidationError):
        catalog.create_product(
            conn,
            customer_code="ACME",
            sku="X",
            name="X",
            shelf_life_days=-1,
            temp_class="frozen",
        )
    with pytest.raises(ValidationError):
        catalog.create_product(
            conn, customer_code="ACME", sku="bad sku", name="X", temp_class="frozen"
        )


def test_list_products_filters(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Dairy", billing_terms_days=30)
    catalog.create_product(
        conn, customer_code="ACME", sku="PEAS", name="Frozen peas", temp_class="frozen"
    )
    catalog.create_product(
        conn, customer_code="ACME", sku="MILK", name="Fresh milk", temp_class="chilled"
    )
    catalog.create_product(
        conn, customer_code="BETA", sku="CHEESE", name="Cheddar", temp_class="chilled"
    )
    catalog.set_product_status(conn, "ACME", "MILK", "discontinued")
    assert [p["sku"] for p in catalog.list_products(conn, customer_code="ACME")] == [
        "MILK",
        "PEAS",
    ]
    chilled = catalog.list_products(conn, temp_class="chilled", status="active")
    assert [p["sku"] for p in chilled] == ["CHEESE"]
    assert [p["sku"] for p in catalog.list_products(conn, search="peas")] == ["PEAS"]


def test_update_product_and_temp_class_guard(conn: sqlite3.Connection) -> None:
    location_id = seed_chamber_and_location(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    product = catalog.create_product(
        conn, customer_code="ACME", sku="PEAS", name="Peas", temp_class="frozen"
    )
    # No stock yet: reclassifying is allowed.
    updated = catalog.update_product(
        conn,
        "ACME",
        "PEAS",
        temp_class="chilled",
        allowed_chamber_kinds=["chiller"],
        name="Peas 5kg",
    )
    assert updated["temp_class"] == "chilled"
    assert updated["allowed_chamber_kinds"] == ["chiller"]
    seed_stock(
        conn,
        product_id=int(product["id"]),
        location_id=location_id,
        lot_code="L1",
        expiry="2027-01-01",
        qty=10,
    )
    with pytest.raises(StateError, match="temperature class cannot change"):
        catalog.update_product(conn, "ACME", "PEAS", temp_class="frozen")
    # Other fields still update with stock present.
    assert catalog.update_product(conn, "ACME", "PEAS", weight_grams=5000)["weight_grams"] == 5000


def test_product_status_transitions(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_product(conn, customer_code="ACME", sku="PEAS", name="Peas", temp_class="frozen")
    with pytest.raises(StateError, match="already active"):
        catalog.set_product_status(conn, "ACME", "PEAS", "active")
    assert (
        catalog.set_product_status(conn, "ACME", "PEAS", "discontinued")["status"] == "discontinued"
    )
    assert catalog.set_product_status(conn, "ACME", "PEAS", "active")["status"] == "active"


def test_product_summary_stock_position(conn: sqlite3.Connection) -> None:
    location_id = seed_chamber_and_location(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    product = catalog.create_product(
        conn, customer_code="ACME", sku="PEAS", name="Peas", temp_class="frozen"
    )
    empty = catalog.product_summary(conn, "ACME", "PEAS")
    assert empty["units_on_hand"] == 0
    assert empty["earliest_expiry"] is None
    seed_stock(
        conn,
        product_id=int(product["id"]),
        location_id=location_id,
        lot_code="L2",
        expiry="2027-06-01",
        qty=40,
        reserved=10,
    )
    seed_stock(
        conn,
        product_id=int(product["id"]),
        location_id=location_id,
        lot_code="L1",
        expiry="2027-01-15",
        qty=25,
    )
    # A depleted lot with an earlier expiry must not count as earliest.
    seed_stock(
        conn,
        product_id=int(product["id"]),
        location_id=location_id,
        lot_code="L0",
        expiry="2026-01-01",
        qty=0,
    )
    summary = catalog.product_summary(conn, "ACME", "PEAS")
    assert summary["units_on_hand"] == 65
    assert summary["units_reserved"] == 10
    assert summary["units_available"] == 55
    assert summary["lot_count"] == 2
    assert summary["location_count"] == 1
    assert summary["earliest_expiry"] == "2027-01-15"
