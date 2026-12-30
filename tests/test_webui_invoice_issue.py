"""A draft invoice can be issued from its own page.

Creating a draft lands the operator on the invoice page, and the
README day says "then Issue invoice on the draft". The button must
be there, not only back on the Billing page.
"""

from __future__ import annotations

from frostline import webui_pages

DRAFT = {
    "number": "INV-2026-0001",
    "customer_code": "HARBOUR",
    "status": "draft",
    "period_start": "2026-12-01",
    "period_end": "2026-12-31",
    "subtotal_cents": 21300,
    "tax_cents": 2130,
    "total_cents": 23430,
    "paid_cents": 0,
    "lines": [],
}


def test_draft_invoice_page_offers_issue_button() -> None:
    body = webui_pages.invoice_page(invoice=dict(DRAFT))
    assert "action='/billing/issue'" in body
    assert "name='number' value='INV-2026-0001'" in body
    assert "Issue invoice" in body


def test_issued_invoice_page_has_no_issue_button() -> None:
    body = webui_pages.invoice_page(invoice={**DRAFT, "status": "issued"})
    assert "Issue invoice" not in body
