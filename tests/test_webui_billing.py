"""Billing from the operator screen: price list, preview, issue.

Direct handler calls against a real database, the way the screen
routes will call them. January activity is seeded with known
unit-days and handling quantities, so every amount below is exact:
storage 2260 unit-days, receiving 100, picking 40, one shipment.
"""

from __future__ import annotations

import sqlite3

import pytest

from billing_helpers import seed_january_activity
from frostline import webui_billing, webui_pages
from frostline.errors import FrostlineError, ValidationError

CARD_FORM = {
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
}
PERIOD_FORM = {
    "customer_code": "ACME",
    "period_start": "2026-01-01",
    "period_end": "2026-01-31",
    "rate_card_id": "",
}


def test_preview_without_price_list_refuses_and_saves_nothing(
    conn: sqlite3.Connection,
) -> None:
    seed_january_activity(conn)
    with pytest.raises(FrostlineError, match="no active rate card"):
        webui_billing.handle_preview(conn, dict(PERIOD_FORM))
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0


def test_typed_price_list_previews_exact_charges(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    body = webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")
    assert "Standard 2026" in body and "(site default) saved" in body
    assert "10.00%" in body

    preview = webui_billing.handle_preview(conn, dict(PERIOD_FORM))
    assert "Storage 2260 unit-days" in preview
    assert "received 100 units" in preview
    assert "picked 40 units" in preview
    assert "shipped 1 orders" in preview
    # 2260x0.10 + 100x0.50 + 40x0.30 + 5.00 = 293.00; tax 10% = 29.30.
    assert "Subtotal 293.00" in preview
    assert "tax (10.00%) 29.30" in preview
    assert "total 322.30" in preview
    assert "Nothing is saved yet" in preview
    assert "Create draft invoice" in preview
    # Previewing persisted nothing.
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0


def test_generate_then_issue_from_screen(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")

    draft = webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")
    assert draft["status"] == "draft"
    assert draft["total_cents"] == 32230
    assert draft["tax_cents"] == 2930

    body = webui_billing.billing_page(conn)
    assert "Draft invoices" in body
    assert "Issue invoice" in body
    assert str(draft["number"]) in body

    issued = webui_billing.handle_issue(conn, {"number": str(draft["number"])}, "sam")
    assert issued["status"] == "issued"
    assert issued["total_cents"] == 32230
    assert issued["due_at"]
    # Issuing twice is refused in plain language, not silently repeated.
    with pytest.raises(FrostlineError, match="only a draft can be issued"):
        webui_billing.handle_issue(conn, {"number": str(draft["number"])}, "sam")


def test_blank_or_bad_prices_are_refused_not_guessed(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    for field, match in (
        ("storage", "storage price per unit-day is blank"),
        ("tax_percent", "tax percent is blank"),
        ("name", "give the price list a name"),
        ("effective_from", "date these prices start"),
    ):
        form = dict(CARD_FORM, **{field: ""})
        with pytest.raises(ValidationError, match=match):
            webui_billing.handle_rate_card(conn, form, "sam")
    with pytest.raises(ValidationError, match="cannot be negative"):
        webui_billing.handle_rate_card(conn, dict(CARD_FORM, picking="-0.30"), "sam")
    with pytest.raises(ValidationError, match="tax percent must be a percentage"):
        webui_billing.handle_rate_card(conn, dict(CARD_FORM, tax_percent="ten"), "sam")
    with pytest.raises(ValidationError, match="cannot exceed 100"):
        webui_billing.handle_rate_card(conn, dict(CARD_FORM, tax_percent="150"), "sam")
    # None of the refused attempts saved a price list.
    assert conn.execute("SELECT COUNT(*) FROM rate_cards").fetchone()[0] == 0


def test_period_mistakes_are_plain(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")
    with pytest.raises(ValidationError, match="choose the customer"):
        webui_billing.handle_preview(conn, dict(PERIOD_FORM, customer_code=""))
    with pytest.raises(ValidationError, match="both period dates"):
        webui_billing.handle_preview(conn, dict(PERIOD_FORM, period_end=""))
    with pytest.raises(FrostlineError, match="customer not found"):
        webui_billing.handle_preview(conn, dict(PERIOD_FORM, customer_code="NOPE"))
    with pytest.raises(ValidationError, match="choose the draft invoice"):
        webui_billing.handle_issue(conn, {"number": ""}, "sam")


def test_customer_price_list_and_escaping(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    form = dict(CARD_FORM, name="<b>ACME</b> deal", customer_code="ACME", tax_percent="8.75")
    body = webui_billing.handle_rate_card(conn, form, "sam")
    assert "for customer ACME" in body
    assert "<b>ACME</b>" not in body
    assert "&lt;b&gt;ACME&lt;/b&gt; deal" in body
    assert "8.75%" in body
    preview = webui_billing.handle_preview(conn, dict(PERIOD_FORM))
    assert "tax (8.75%)" in preview


def test_void_draft_on_screen_then_bill_period_again(
    conn: sqlite3.Connection,
) -> None:
    """Walk-18 friction: a second draft was refused with command-line
    wording and no void control existed on screen."""
    seed_january_activity(conn)
    webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")
    draft = webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")
    number = str(draft["number"])

    # The refusal names the on-screen way out, in plain words.
    with pytest.raises(FrostlineError, match="open that invoice and void it first"):
        webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")

    # Both places a screen user lands offer the void control.
    assert "Void invoice" in webui_billing.billing_page(conn)
    assert "Void invoice" in webui_pages.invoice_page(invoice=draft)

    voided = webui_billing.handle_void(conn, {"number": number}, "sam")
    assert voided["status"] == "void"
    # Voiding again is refused, and a blank choice names the fix.
    with pytest.raises(FrostlineError, match="already void"):
        webui_billing.handle_void(conn, {"number": number}, "sam")
    with pytest.raises(ValidationError, match="choose the invoice to void"):
        webui_billing.handle_void(conn, {"number": ""}, "sam")

    # The period is free again: a fresh draft bills the same total.
    redraft = webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")
    assert redraft["status"] == "draft"
    assert redraft["number"] != number
    assert redraft["total_cents"] == 32230
