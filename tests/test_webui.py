"""The operator screen over real HTTP: a workday and its mistakes.

The server runs on an ephemeral 127.0.0.1 port against a real
database file, exactly as ``frostline web`` serves it, and the tests
drive it with form posts a browser would send.
"""

from __future__ import annotations

import http.client
import re
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlencode

import pytest

from frostline import db as db_module
from frostline import webui
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_product,
    seed_sensor,
)


@pytest.fixture()
def site(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn)
    seed_location(conn, chamber)
    seed_sensor(conn, chamber)
    customer = seed_customer(conn)
    seed_product(conn, customer)
    # INV-1 bills the finished November period, total 100.00. It must
    # not cover the day the workday ships on: shipping into an already
    # invoiced period is refused, because that invoice is priced and
    # the shipping fee would never be billed.
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, 'INV-1', 'issued', '2026-11-01', '2026-11-30', 10000, 0, 10000, 0, "
        "'2026-12-01T00:00:00Z')",
        (customer,),
    )
    conn.commit()
    conn.close()
    server = webui.make_server(str(db_path), port=0, actor="sam")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1]), db_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(
    port: int,
    method: str,
    path: str,
    body: str | bytes = "",
    content_type: str = "",
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": content_type} if content_type else {}
    headers.update(extra_headers or {})
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    text = response.read().decode("utf-8")
    connection.close()
    return response.status, text


_TOKENS: dict[int, str] = {}


def _token(port: int) -> str:
    """Fetch a page and read the hidden form token, as a browser would."""
    if port not in _TOKENS:
        status, home = _request(port, "GET", "/")
        assert status == 200
        match = re.search(r"name='form_token' value='([^']+)'", home)
        assert match, "screen forms must carry the form token"
        _TOKENS[port] = match.group(1)
    return _TOKENS[port]


def _post(
    port: int,
    path: str,
    form: dict[str, str],
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    form = {"form_token": _token(port), **form}
    return _request(
        port,
        "POST",
        path,
        urlencode(form),
        "application/x-www-form-urlencoded",
        extra_headers=extra_headers,
    )


def test_workday_receive_order_ship_and_invoice(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, home = _request(port, "GET", "/")
    assert status == 200
    assert "FZ-01" in home and "operator: sam" in home

    status, received = _post(
        port,
        "/receive",
        {
            "reference": "DEL-1",
            "customer_code": "ACME",
            "sku": "SKU-1",
            "lot_code": "LOT-A",
            "expiry_date": "2027-06-01",
            "expected_qty": "10",
            "qty": "9",
            "damaged_qty": "1",
            "damage_reason": "crushed corner",
            "location_code": "A-01-1",
        },
    )
    assert status == 200
    assert "9 good units put away" in received
    assert "damaged units quarantined" in received

    status, order = _post(
        port,
        "/orders",
        {"reference": "ORD-1", "customer_code": "ACME", "sku": "SKU-1", "qty": "4"},
    )
    assert status == 200 and "Draft order created" in order

    status, confirmed = _post(port, "/order/action", {"reference": "ORD-1", "action": "confirm"})
    assert status == 200
    assert "earliest-expiry lots are reserved" in confirmed
    assert "LOT-A" in confirmed and "2027-06-01" in confirmed

    for action, expected in (
        ("pick", "picked from the reserved lots"),
        ("pack", "packed"),
        ("ship", "shipped"),
    ):
        form = {"reference": "ORD-1", "action": action}
        if action == "ship":
            form.update({"carrier": "ColdHaul", "tracking": "CH-5520"})
        status, body = _post(port, "/order/action", form)
        assert status == 200 and expected in body

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT status FROM orders").fetchone()[0] == "shipped"
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 5
    conn.close()

    status, invoice = _request(port, "GET", "/invoice?number=INV-1")
    assert status == 200 and "total 100.00" in invoice


def test_temperature_alert_acknowledge_and_resolve(site: tuple[int, Path]) -> None:
    port, _ = site
    status, body = _post(
        port,
        "/reading",
        {"sensor_code": "S1", "temp_c": "-5", "recorded_at": "2026-12-26T09:00:00Z"},
    )
    assert status == 200
    assert "opened a temperature alert" in body
    assert "I have seen this" in body

    status, body = _post(port, "/excursion/ack", {"excursion_id": "1", "note": "door left open"})
    assert status == 200 and "acknowledged by sam" in body

    status, body = _post(port, "/excursion/resolve", {"excursion_id": "1", "note": "door closed"})
    assert status == 400
    assert "still ongoing" in body

    status, body = _post(
        port,
        "/reading",
        {"sensor_code": "S1", "temp_c": "-20", "recorded_at": "2026-12-26T10:00:00Z"},
    )
    assert status == 200
    status, body = _post(port, "/excursion/resolve", {"excursion_id": "1", "note": "door closed"})
    assert status == 200 and "resolved" in body


def test_csv_upload_shows_row_errors_before_applying(site: tuple[int, Path]) -> None:
    port, db_path = site
    csv_text = (
        "code,name,billing_terms_days\n"
        "NEWCO,New Company,14\n"
        ",Missing code row,14\n"
        "NEWCO,Duplicate in file,14\n"
    )
    boundary = "----frostline-test-boundary"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="form_token"\r\n\r\n'
        f"{_token(port)}\r\n"
        f'--{boundary}\r\nContent-Disposition: form-data; name="entity"\r\n\r\n'
        "customers\r\n"
        f'--{boundary}\r\nContent-Disposition: form-data; name="csv_file"; '
        'filename="customers.csv"\r\nContent-Type: text/csv\r\n\r\n'
        f"{csv_text}\r\n--{boundary}--\r\n"
    )
    status, page = _request(
        port, "POST", "/import", body, f"multipart/form-data; boundary={boundary}"
    )
    assert status == 200
    assert "not applied" in page
    assert "How to fix it" in page
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM customers WHERE code = 'NEWCO'").fetchone()[0] == 0
    conn.close()

    status, page = _post(
        port,
        "/import",
        {"entity": "customers", "csv_text": csv_text, "apply": "1"},
    )
    assert status == 200
    assert "applied to the warehouse" in page
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM customers WHERE code = 'NEWCO'").fetchone()[0] == 1
    conn.close()


def test_mistakes_are_plain_and_change_nothing(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, body = _post(
        port,
        "/receive",
        {
            "reference": "DEL-X",
            "customer_code": "NOPE",
            "sku": "SKU-1",
            "lot_code": "LOT-X",
            "expected_qty": "5",
            "qty": "5",
            "location_code": "A-01-1",
        },
    )
    assert status == 200
    assert "customer not found" in body
    assert "Nothing was received" in body
    assert "value='DEL-X'" in body and "value='NOPE'" in body
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
    conn.close()

    status, body = _request(port, "GET", "/no-such-page")
    assert status == 404 and "does not exist" in body


def test_over_receive_refusal_books_nothing_and_same_reference_retries(
    site: tuple[int, Path],
) -> None:
    port, db_path = site
    form = {
        "reference": "DEL-OVER",
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-OVER",
        "expiry_date": "2027-06-01",
        "expected_qty": "10",
        "qty": "12",
        "damaged_qty": "0",
        "location_code": "A-01-1",
    }
    status, body = _post(port, "/receive", form)
    assert status == 200
    assert "more than the 10 expected" in body
    assert "Accept extra units beyond expected" in body
    assert "name='allow_over'" in body
    assert "value='DEL-OVER'" in body
    conn = sqlite3.connect(db_path)
    # The refusal booked no receipt, so the reference is not spent.
    assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 0
    conn.close()

    # Correcting Expected units and resubmitting the same reference works.
    status, body = _post(port, "/receive", {**form, "expected_qty": "12"})
    assert status == 200 and "12 good units put away" in body

    # Ticking the accept-extra box is the other remedy, on a fresh delivery.
    status, body = _post(
        port,
        "/receive",
        {
            **form,
            "reference": "DEL-OVER-2",
            "lot_code": "LOT-OVER-2",
            "expected_qty": "5",
            "qty": "6",
            "allow_over": "1",
        },
    )
    assert status == 200 and "6 good units put away" in body
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT SUM(qty_units) FROM stock").fetchone()[0] == 18
    conn.close()


def test_blank_damage_reason_and_blank_alert_note_refused(
    site: tuple[int, Path],
) -> None:
    port, db_path = site
    form = {
        "reference": "DEL-DMG",
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-DMG",
        "expiry_date": "2027-06-01",
        "expected_qty": "10",
        "qty": "8",
        "damaged_qty": "2",
        "damage_reason": "  ",
        "location_code": "A-01-1",
    }
    status, body = _post(port, "/receive", form)
    assert status == 200 and "need a damage reason" in body and "value='DEL-DMG'" in body
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
    conn.close()
    status, body = _post(port, "/receive", {**form, "damage_reason": "crushed corner"})
    assert status == 200 and "8 good units put away" in body

    status, _ = _post(
        port,
        "/reading",
        {"sensor_code": "S1", "temp_c": "-5", "recorded_at": "2026-12-26T09:00:00Z"},
    )
    assert status == 200
    status, body = _post(port, "/excursion/ack", {"excursion_id": "1", "note": " "})
    assert status == 400 and "needs a note saying what you saw" in body
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT status FROM excursions WHERE id = 1").fetchone()[0] == "open"
    conn.close()
    status, body = _post(port, "/excursion/ack", {"excursion_id": "1", "note": "door open"})
    assert status == 200 and "acknowledged by sam" in body


@pytest.fixture()
def fresh_site(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    """A brand-new empty database, as on the first morning."""
    db_path = tmp_path / "fresh.db"
    conn = db_module.connect(db_path)
    conn.close()
    server = webui.make_server(str(db_path), port=0, actor="sam")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1]), db_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_fresh_database_setup_flow_over_http(fresh_site: tuple[int, Path]) -> None:
    port, db_path = fresh_site
    status, home = _request(port, "GET", "/")
    assert status == 200
    assert "New cold store?" in home and "/setup" in home
    for label in ("Set up", "Billing", "Import orders", "Temperature proof"):
        assert label in home

    status, page = _request(port, "GET", "/setup")
    assert status == 200 and "Not yet: Cold room (0 recorded)" in page

    steps = [
        {
            "action": "chamber",
            "code": "FZ1",
            "name": "Freezer one",
            "kind": "freezer",
            "temp_min_c": "-25",
            "temp_max_c": "-18",
            "target_c": "-20",
        },
        {"action": "sensor", "chamber_code": "FZ1", "code": "FZ1-S1", "name": "Door sensor"},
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
        {
            "action": "customer",
            "code": "ACME",
            "name": "Acme Foods",
            "email": "",
            "phone": "",
            "billing_terms_days": "14",
            "credit_limit": "",
        },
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
    ]
    body = ""
    for form in steps:
        status, body = _post(port, "/setup", form)
        assert status == 200
    assert "Setup is complete" in body

    conn = sqlite3.connect(db_path)
    for table in ("chambers", "sensors", "locations", "customers", "products", "rate_cards"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1, table
    conn.close()

    status, home = _request(port, "GET", "/")
    assert status == 200 and "FZ1" in home and "New cold store?" not in home


def test_orders_import_check_over_http(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, page = _request(port, "GET", "/orders/import")
    assert status == 200 and "Check / import orders file" in page

    faulty = (
        "reference,customer_code,sku,qty,requested_ship_at,carrier,note\n"
        "ORD-9,ACME,SKU-1,10,2026-12-29T14:00:00Z,ColdHaul,\n"
        "ORD-10,ACME,SKU-1,,29/12/2026,ColdHaul,\n"
    )
    status, body = _post(port, "/orders/import", {"csv_text": faulty})
    assert status == 200
    assert "Check only: nothing was created" in body
    assert "ORD-10" in body and "qty must be a whole number" in body
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    conn.close()


def test_temperature_proof_page_over_http(site: tuple[int, Path]) -> None:
    port, _ = site
    status, _ = _post(
        port,
        "/reading",
        {"sensor_code": "S1", "temp_c": "-20", "recorded_at": "2026-12-28T00:00:00Z"},
    )
    assert status == 200
    status, body = _request(
        port,
        "GET",
        "/temperature-proof?chamber=FZ-01&since=2026-12-28T00:00:00Z&until=2026-12-28T02:00:00Z&max_gap_minutes=60",
    )
    assert status == 200
    assert "Temperature proof" in body and "FZ-01" in body
    assert "Time in band" in body and "Coverage" in body


def test_billing_preview_over_http(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, page = _request(port, "GET", "/billing")
    assert status == 200 and "Billing" in page

    status, body = _post(
        port,
        "/billing/rate-card",
        {
            "name": "Standard 2026",
            "customer_code": "",
            "effective_from": "2026-01-01",
            "effective_to": "",
            "storage": "0.10",
            "receiving": "0.50",
            "picking": "0.30",
            "shipping": "5.00",
            "min_charge": "0",
            "tax_percent": "10",
        },
    )
    assert status == 200 and "Standard 2026" in body

    status, body = _post(
        port,
        "/billing/preview",
        {
            "customer_code": "ACME",
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
            "rate_card_id": "",
        },
    )
    assert status == 200
    assert "Nothing is saved yet" in body and "Create draft invoice" in body
    conn = sqlite3.connect(db_path)
    # Only the seeded INV-1 exists; previewing saved no new invoice.
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 1
    conn.close()


def test_foreign_origin_post_refused_and_changes_nothing(site: tuple[int, Path]) -> None:
    port, db_path = site
    form = {"reference": "ORD-EVIL", "customer_code": "ACME", "sku": "SKU-1", "qty": "1"}
    # Even with a valid token, a foreign Origin means another site sent it.
    status, body = _post(port, "/orders", form, {"Origin": "https://evil.example"})
    assert status == 400
    assert "That did not work" in body
    # And a post with no token at all is refused the same way.
    status, body = _request(
        port,
        "POST",
        "/orders",
        urlencode(form),
        "application/x-www-form-urlencoded",
    )
    assert status == 400
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    conn.close()


def test_cancel_confirmed_order_releases_reservation(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, _ = _post(
        port,
        "/receive",
        {
            "reference": "DEL-2",
            "customer_code": "ACME",
            "sku": "SKU-1",
            "lot_code": "LOT-B",
            "expiry_date": "2027-06-01",
            "expected_qty": "10",
            "qty": "10",
            "damaged_qty": "0",
            "location_code": "A-01-1",
        },
    )
    assert status == 200
    status, _ = _post(
        port,
        "/orders",
        {"reference": "ORD-2", "customer_code": "ACME", "sku": "SKU-1", "qty": "4"},
    )
    assert status == 200
    status, confirmed = _post(port, "/order/action", {"reference": "ORD-2", "action": "confirm"})
    assert status == 200
    assert "Cancel order and release reserved stock" in confirmed

    status, body = _post(port, "/order/cancel", {"reference": "ORD-2", "reason": "customer rang"})
    assert status == 200
    assert "cancelled" in body and "4 reserved unit(s) released" in body

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT status FROM orders WHERE reference = 'ORD-2'").fetchone()[0] == (
        "cancelled"
    )
    assert conn.execute("SELECT reserved_units FROM stock").fetchone()[0] == 0
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 10
    conn.close()

    status, page = _request(port, "GET", "/order?ref=ORD-2")
    assert status == 200 and "Cancel order" not in page


def test_record_invoice_payment_over_http(site: tuple[int, Path]) -> None:
    port, db_path = site
    status, page = _request(port, "GET", "/payments")
    assert status == 200
    assert "Payments" in page and "INV-1" in page and "Record a payment" in page
    assert "Create backup" in page

    status, body = _post(
        port,
        "/payments/record",
        {
            "number": "INV-1",
            "amount": "40.00",
            "received_on": "",
            "method": "bank",
            "reference": "BANK-REF-1",
        },
    )
    assert status == 200
    assert "paid 40.00" in body and "remaining 60.00" in body
    # A part payment is named as such everywhere the status shows,
    # not left reading like an untouched issued invoice.
    assert "issued (part-paid)" in body
    status, page = _request(port, "GET", "/invoices")
    assert status == 200 and "issued (part-paid)" in page
    status, page = _request(port, "GET", "/invoice?number=INV-1")
    assert status == 200 and "issued (part-paid)" in page

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT paid_cents FROM invoices WHERE number = 'INV-1'").fetchone()[0] == (
        4000
    )
    conn.close()

    status, body = _post(
        port,
        "/payments/record",
        {
            "number": "INV-1",
            "amount": "60.00",
            "received_on": "",
            "method": "bank",
            "reference": "BANK-REF-2",
        },
    )
    assert status == 200
    assert "remaining 0.00" in body and "invoice is now paid" in body
    assert "part-paid" not in body
