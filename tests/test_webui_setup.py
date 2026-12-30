"""First-run setup screen: an empty database becomes a working site.

The handlers are called directly with the form dictionaries a
browser post produces, against a real empty database, in the order
a new operator would work through the checklist.
"""

from __future__ import annotations

import sqlite3

from frostline import webui_setup


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_empty_database_shows_checklist_and_first_form(conn: sqlite3.Connection) -> None:
    body = webui_setup.setup_page(conn)
    assert "Not yet: Cold room (0 recorded)" in body
    assert "Not yet: Price list (rate card) (0 recorded)" in body
    assert "Add a cold room first" in body
    assert "Add a customer first" in body
    # No invented limits or prices are pre-filled for the operator.
    assert "value='-18" not in body
    assert "value='30'" not in body


def test_full_setup_in_checklist_order(conn: sqlite3.Connection) -> None:
    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "chamber",
            "code": "FZ1",
            "name": "Freezer one",
            "kind": "freezer",
            "temp_min_c": "-25",
            "temp_max_c": "-18",
            "target_c": "-20",
        },
        actor="sam",
    )
    assert "Cold room FZ1 added" in body
    assert "Done: Cold room (1 recorded)" in body

    body = webui_setup.handle_setup_post(
        conn,
        {"action": "sensor", "chamber_code": "FZ1", "code": "FZ1-S1", "name": "Door sensor"},
        actor="sam",
    )
    assert "Sensor FZ1-S1 added" in body

    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "location",
            "chamber_code": "FZ1",
            "code": "A-01-1",
            "kind": "pallet",
            "capacity_units": "40",
            "aisle": "A",
            "rack": "01",
            "level": "1",
            "position": "",
        },
        actor="sam",
    )
    assert "Location A-01-1 added" in body

    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "customer",
            "code": "ACME",
            "name": "Acme Foods",
            "email": "",
            "phone": "",
            "billing_terms_days": "14",
            "credit_limit": "",
        },
        actor="sam",
    )
    assert "Customer ACME added" in body

    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "product",
            "customer_code": "ACME",
            "sku": "PEAS-1KG",
            "name": "Frozen peas 1kg",
            "unit": "case",
            "temp_class": "frozen",
            "shelf_life_days": "",
            "weight_grams": "1000",
        },
        actor="sam",
    )
    assert "Product PEAS-1KG added" in body

    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "rate_card",
            "name": "Standard 2027",
            "customer_code": "ACME",
            "effective_from": "2027-01-01",
            "effective_to": "",
            "storage_price": "0.02",
            "receiving_price": "0.50",
            "picking_price": "0.25",
            "shipping_price": "5.00",
            "min_charge": "10.00",
            "tax_percent": "8.75",
        },
        actor="sam",
    )
    assert "Price list Standard 2027 added" in body
    assert "Setup is complete" in body
    for table in ("chambers", "sensors", "locations", "customers", "products", "rate_cards"):
        assert _count(conn, table) == 1, table
    card = conn.execute(
        "SELECT storage_cents_per_unit_day, shipping_cents_per_order, tax_rate_bps FROM rate_cards"
    ).fetchone()
    assert tuple(card) == (2, 500, 875)


def test_missing_limits_and_terms_are_errors_not_defaults(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "chamber",
            "code": "FZ1",
            "name": "Freezer one",
            "kind": "freezer",
            "temp_min_c": "",
            "temp_max_c": "-18",
            "target_c": "-20",
        },
    )
    assert "Coldest allowed is required" in body
    assert "Nothing was saved" in body
    assert _count(conn, "chambers") == 0

    body = webui_setup.handle_setup_post(
        conn,
        {"action": "customer", "code": "ACME", "name": "Acme", "billing_terms_days": ""},
    )
    assert "Days to pay an invoice is required" in body
    assert _count(conn, "customers") == 0


def test_domain_refusals_are_shown_and_save_nothing(conn: sqlite3.Connection) -> None:
    chamber = {
        "action": "chamber",
        "code": "FZ1",
        "name": "Freezer one",
        "kind": "freezer",
        "temp_min_c": "-25",
        "temp_max_c": "-18",
        "target_c": "-20",
    }
    webui_setup.handle_setup_post(conn, chamber)
    duplicate = webui_setup.handle_setup_post(conn, chamber)
    assert "already exists" in duplicate
    assert _count(conn, "chambers") == 1

    inverted = webui_setup.handle_setup_post(
        conn, {**chamber, "code": "FZ2", "temp_min_c": "-10", "temp_max_c": "-20"}
    )
    assert "Nothing was saved" in inverted
    assert _count(conn, "chambers") == 1

    unknown_room = webui_setup.handle_setup_post(
        conn, {"action": "sensor", "chamber_code": "NOPE", "code": "S1"}
    )
    assert "Nothing was saved" in unknown_room
    assert _count(conn, "sensors") == 0


def test_bad_price_and_tax_are_plain_errors(conn: sqlite3.Connection) -> None:
    form = {
        "action": "rate_card",
        "name": "Standard",
        "customer_code": "",
        "effective_from": "2027-01-01",
        "storage_price": "two cents",
        "receiving_price": "0",
        "picking_price": "0",
        "shipping_price": "0",
        "min_charge": "0",
        "tax_percent": "10",
    }
    body = webui_setup.handle_setup_post(conn, form)
    assert "Storage price must be a money amount" in body
    assert _count(conn, "rate_cards") == 0

    body = webui_setup.handle_setup_post(
        conn, {**form, "storage_price": "0.02", "tax_percent": "8.755"}
    )
    assert "at most two decimal places" in body
    assert _count(conn, "rate_cards") == 0


def test_operator_text_is_escaped(conn: sqlite3.Connection) -> None:
    body = webui_setup.handle_setup_post(
        conn,
        {
            "action": "customer",
            "code": "ACME",
            "name": "<script>alert(1)</script>",
            "billing_terms_days": "14",
        },
    )
    assert "<script>alert(1)</script>" not in body
    assert _count(conn, "customers") == 1
