"""An issued invoice page names its payment due date.

Issuing lands the operator on the invoice page. That is the moment
they tell the customer when to pay, so the due date belongs there,
not only on the Payments page.
"""

from __future__ import annotations

from frostline import webui_pages

ISSUED = {
    "number": "INV-2026-0001",
    "customer_code": "HARBOUR",
    "status": "issued",
    "period_start": "2026-12-01",
    "period_end": "2026-12-31",
    "issued_at": "2026-12-29T16:09:58Z",
    "due_at": "2027-01-28",
    "subtotal_cents": 21300,
    "tax_cents": 2130,
    "total_cents": 23430,
    "paid_cents": 0,
    "lines": [],
}


def test_issued_invoice_page_names_due_date() -> None:
    body = webui_pages.invoice_page(invoice=dict(ISSUED))
    assert "payment due 2027-01-28" in body


def test_draft_invoice_page_has_no_due_date_yet() -> None:
    body = webui_pages.invoice_page(
        invoice={**ISSUED, "status": "draft", "issued_at": "", "due_at": ""}
    )
    assert "payment due" not in body
