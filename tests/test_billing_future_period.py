"""Invoices only for a finished period; preview estimates until today.

The clock is fixed at 2026-12-15, so the last day that can be billed
is 2026-12-14, the day before today. Hand money, from the standard
card (storage 10c/unit-day, receiving 50c, picking 30c, shipping
500c, tax 10%): ACME receives 100 units on Nov 1 and 40 are picked
and shipped on Nov 11, so November unit-days are 10*100 + 20*60 =
2200, December 1-14 unit-days are 14*60 = 840, and December 1-15
unit-days are 15*60 = 900.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from billing_helpers import make_card, seed_customer, seed_lot, seed_movement, seed_order
from frostline import (
    billing,
    billing_extras_runs,
    billing_invoices,
    billing_rates,
    webui_billing,
    webui_pages,
)
from frostline.errors import ValidationError

TODAY = date(2026, 12, 15)
TODAY_TEXT = "2026-12-15"
LAST_ALLOWED = "2026-12-14"
TOMORROW = "2026-12-16"


def _fix_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(billing_rates, "today_utc", lambda: TODAY)


def _seed(conn: sqlite3.Connection) -> int:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 100, "2026-11-01")
    seed_movement(conn, lot_id, "pick", -40, "2026-11-11")
    seed_movement(conn, lot_id, "ship", -40, "2026-11-11")
    seed_order(conn, customer_id, "ORD-NOV", "2026-11-11")
    make_card(conn, effective_from="2026-11-01")
    return lot_id


def test_open_period_refused_everywhere_preview_estimates_until_today(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    _seed(conn)
    period = {"period_start": "2026-12-01", "period_end": TOMORROW}

    # Preview accepts the open period, stored only until today:
    # 900 unit-days of storage at 10c = 9000, tax 10% = 900, total
    # 9900. The extra day to Dec 16 is not charged.
    preview = billing.preview_charges(conn, customer_code="ACME", **period)
    assert preview["estimate"] is True
    assert preview["estimate_through"] == TODAY_TEXT
    assert preview["requested_period_end"] == TOMORROW
    assert preview["last_billable_day"] == LAST_ALLOWED
    assert preview["period_end"] == TODAY_TEXT
    assert preview["unit_days"] == 900
    assert preview["subtotal_cents"] == 9000
    assert preview["tax_cents"] == 900
    assert preview["total_cents"] == 9900

    prorated_preview = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", **period
    )
    assert prorated_preview["estimate"] is True
    assert prorated_preview["estimate_through"] == TODAY_TEXT
    assert prorated_preview["requested_period_end"] == TOMORROW
    assert prorated_preview["period_end"] == TODAY_TEXT
    assert prorated_preview["unit_days"] == 900
    assert prorated_preview["total_cents"] == 9900

    # A period ending today is still open: same estimate until today.
    ending_today = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-12-01", period_end=TODAY_TEXT
    )
    assert ending_today["estimate"] is True
    assert ending_today["estimate_through"] == TODAY_TEXT
    assert ending_today["total_cents"] == 9900

    # The screen preview says "until today" and offers no draft button.
    body = webui_billing.handle_preview(
        conn,
        {
            "customer_code": "ACME",
            "period_start": "2026-12-01",
            "period_end": TOMORROW,
            "rate_card_id": "",
        },
    )
    assert "Estimate until today" in body
    assert TODAY_TEXT in body
    assert LAST_ALLOWED in body
    assert "Billing days are counted in UTC and end at midnight UTC." in body
    assert "total 99.00" in body
    assert "Create draft invoice" not in body

    # Every way of creating the invoice refuses a period ending
    # today or later, naming the last allowed day. Force included.
    for end in (TODAY_TEXT, TOMORROW):
        open_period = {"period_start": "2026-12-01", "period_end": end}
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            billing_invoices.generate_invoice(conn, customer_code="ACME", **open_period)
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            billing_invoices.generate_invoice(conn, customer_code="ACME", force=True, **open_period)
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            billing_extras_runs.generate_invoice_prorated(conn, customer_code="ACME", **open_period)
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            billing_extras_runs.billing_run(conn, **open_period)
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            billing_extras_runs.billing_run(conn, dry_run=True, prorated=True, **open_period)
        with pytest.raises(ValidationError, match=LAST_ALLOWED):
            webui_billing.handle_generate(
                conn,
                {
                    "customer_code": "ACME",
                    "period_start": "2026-12-01",
                    "period_end": end,
                    "rate_card_id": "",
                },
                "sam",
            )
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0


def test_finished_period_passes_and_november_numbers_unchanged(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    _seed(conn)
    beta_id = seed_customer(conn, "BETA")
    beta_lot = seed_lot(conn, beta_id)
    seed_movement(conn, beta_lot, "receive", 10, "2026-12-01")

    # A run ending yesterday, the last allowed day, bills both:
    # ACME storage 840*10 = 8400, tax 840, total 9240. BETA stores
    # 10 units for 14 days (140 unit-days, 1400) plus receiving
    # 10*50 = 500, subtotal 1900, tax 190, total 2090.
    run = billing_extras_runs.billing_run(conn, period_start="2026-12-01", period_end=LAST_ALLOWED)
    assert run["generated_total_cents"] == 9240 + 2090
    assert {o["customer_code"]: o["outcome"] for o in run["outcomes"]} == {
        "ACME": "generated",
        "BETA": "generated",
    }

    # The old November period still prices exactly as before:
    # storage 2200*10 = 22000, receiving 100*50 = 5000, picking
    # 40*30 = 1200, shipping 500; subtotal 28700, tax 2870.
    november = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    kinds = {line["kind"]: line["amount_cents"] for line in november["lines"]}
    assert kinds == {
        "storage": 22000,
        "receiving": 5000,
        "picking": 1200,
        "shipping": 500,
    }
    assert november["subtotal_cents"] == 28700
    assert november["tax_cents"] == 2870
    assert november["total_cents"] == 31570

    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    assert preview["estimate"] is False
    assert preview["estimate_through"] == "2026-11-30"
    assert preview["requested_period_end"] == "2026-11-30"
    assert preview["total_cents"] == 31570


def test_prorated_finished_period_passes_exactly(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    _seed(conn)
    invoice = billing_extras_runs.generate_invoice_prorated(
        conn, customer_code="ACME", period_start="2026-12-01", period_end=LAST_ALLOWED
    )
    assert invoice["period_end"] == LAST_ALLOWED
    assert invoice["subtotal_cents"] == 8400
    assert invoice["tax_cents"] == 840
    assert invoice["total_cents"] == 9240


def test_issue_refuses_old_draft_created_before_period_finished(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    _seed(conn)
    draft = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    # An old draft made on Nov 15, before the November period had
    # finished: its amounts were projected, so issuing refuses and
    # says to cancel and recreate, even though November is over now.
    conn.execute(
        "UPDATE invoices SET created_at = '2026-11-15T09:00:00Z' WHERE number = ?",
        (draft["number"],),
    )
    conn.commit()
    with pytest.raises(ValidationError, match=r"(?i)cancel.*recreate"):
        billing_invoices.issue_invoice(conn, str(draft["number"]))
    assert billing_invoices.get_invoice(conn, str(draft["number"]))["status"] == "draft"

    # Cancel it and recreate for the finished period: issuing works
    # and the November money is unchanged.
    billing_invoices.void_invoice(conn, str(draft["number"]))
    recreated = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    issued = billing_invoices.issue_invoice(conn, str(recreated["number"]))
    assert issued["status"] == "issued"
    assert issued["total_cents"] == 31570
    invoice_body = webui_pages.invoice_page(invoice=issued)
    assert "Billing days are counted in UTC and end at midnight UTC." in invoice_body


def test_delivery_after_invoice_issued_is_billed_in_later_period(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    lot_id = _seed(conn)
    november = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    issued = billing_invoices.issue_invoice(conn, str(november["number"]))
    assert issued["total_cents"] == 31570

    # A delivery of 20 units arrives on Dec 10, after the November
    # invoice was issued. It is billed in the next finished period:
    # Dec 1-9 at 60 units (540) and Dec 10-14 at 80 units (400)
    # give 940 unit-days, storage 9400, receiving 20*50 = 1000,
    # subtotal 10400, tax 1040, total 11440.
    seed_movement(conn, lot_id, "receive", 20, "2026-12-10")
    december = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-12-01", period_end=LAST_ALLOWED
    )
    kinds = {line["kind"]: line["amount_cents"] for line in december["lines"]}
    assert kinds == {"storage": 9400, "receiving": 1000}
    assert december["subtotal_cents"] == 10400
    assert december["tax_cents"] == 1040
    assert december["total_cents"] == 11440
    # The issued November invoice did not move.
    assert billing_invoices.get_invoice(conn, str(november["number"]))["total_cents"] == 31570


def test_movements_either_side_of_midnight_utc_billed_once_in_their_day(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fix_clock(monkeypatch)
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    make_card(conn, effective_from="2026-12-01")
    # 10 units arrive at 23:59 UTC on Dec 13 and 10 more at 00:01
    # UTC on Dec 14. Billing days end at midnight UTC, so each
    # receiving charge belongs to exactly one day's period.
    for stamp in ("2026-12-13T23:59:00Z", "2026-12-14T00:01:00Z"):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
            ("receive", lot_id, 10, stamp),
        )
    conn.commit()

    # Dec 13 alone: 10 unit-days stored, 10 received.
    # Storage 100 + receiving 500 = 600, tax 60, total 660.
    first = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-12-13", period_end="2026-12-13"
    )
    assert {line["kind"]: line["amount_cents"] for line in first["lines"]} == {
        "storage": 100,
        "receiving": 500,
    }
    assert first["total_cents"] == 660

    # Dec 14 alone: 20 units stored that day, the other 10 received.
    # Storage 200 + receiving 500 = 700, tax 70, total 770. Neither
    # receiving charge is billed twice.
    second = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-12-14", period_end="2026-12-14"
    )
    assert {line["kind"]: line["amount_cents"] for line in second["lines"]} == {
        "storage": 200,
        "receiving": 500,
    }
    assert second["total_cents"] == 770
