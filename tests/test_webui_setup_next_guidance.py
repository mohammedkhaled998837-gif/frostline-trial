"""Setup next-step guidance must not strand the second location/product.

The working day needs two storage locations and two products, but
the checklist marks each step Done after the first one. If the
confirmation message then sends the operator straight to the next
form, they finish setup with A-01-2 and PEAS-10KG missing and meet
unknown-location / unknown-SKU refusals when the delivery file is
checked. The message after adding a location or a product must say
to add another one first if the site (or the day) has more.
"""

from __future__ import annotations

import sqlite3

from frostline import webui_setup


def _post(conn: sqlite3.Connection, form: dict[str, str]) -> str:
    return webui_setup.handle_setup_post(conn, form, actor="sam")


def test_location_message_says_add_another_before_customer(
    conn: sqlite3.Connection,
) -> None:
    _post(
        conn,
        {
            "action": "chamber",
            "code": "FZ-01",
            "name": "Freezer 1",
            "kind": "freezer",
            "temp_min_c": "-25",
            "temp_max_c": "-18",
            "target_c": "-21",
        },
    )
    body = _post(
        conn,
        {
            "action": "location",
            "chamber_code": "FZ-01",
            "code": "A-01-1",
            "kind": "pallet",
        },
    )
    assert "Location A-01-1 added" in body
    assert "add another location" in body.lower()
    assert "here first" in body.lower()


def test_product_message_says_add_another_before_price_list(
    conn: sqlite3.Connection,
) -> None:
    _post(
        conn,
        {
            "action": "customer",
            "code": "HARBOUR",
            "name": "Harbour Foods",
            "billing_terms_days": "30",
        },
    )
    body = _post(
        conn,
        {
            "action": "product",
            "customer_code": "HARBOUR",
            "sku": "SALMON-5KG",
            "name": "Salmon fillets 5 kg",
            "unit": "case",
            "temp_class": "frozen",
            "allowed_chamber_kinds": "freezer",
        },
    )
    assert "Product SALMON-5KG added" in body
    assert "add another product" in body.lower()
    assert "here first" in body.lower()
