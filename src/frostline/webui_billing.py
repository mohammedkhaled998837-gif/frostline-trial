"""Billing forms for the local operator screen.

The invoices page used to be read-only: pricing a period, previewing
the charges, and issuing the invoice all needed the command line,
even though the working-day guide promises every step from the
screen. This module closes that gap with the same domain services
the CLI calls (rate cards, charge preview, draft generation,
issuing), so the screen can never price or issue something the CLI
would refuse.

Prices come only from a rate card the operator entered on this page
(or earlier on the CLI); tax is the percentage typed on that card.
Nothing is defaulted or invented here: a blank price is refused, not
guessed as zero, and a preview saves nothing until the operator
asks for a draft invoice.

Routing (wired by :mod:`frostline.webui`):

- ``GET /billing`` -> ``billing_page(conn)``
- ``POST /billing/rate-card`` -> ``handle_rate_card(conn, form, actor)``
- ``POST /billing/preview`` -> ``handle_preview(conn, form)``
- ``POST /billing/generate`` -> ``handle_generate(conn, form, actor)``
  returns the draft invoice dict for the existing invoice page
- ``POST /billing/issue`` -> ``handle_issue(conn, form, actor)``
  returns the issued invoice dict
- ``POST /billing/void`` -> ``handle_void(conn, form, actor)``
  returns the voided invoice dict, so a draft made for the wrong
  period can be cancelled on screen and the period billed again

Every handler raises :class:`~frostline.errors.FrostlineError` with a
plain-language message on refusal, exactly like the other screen
actions, and changes nothing when it refuses.
"""

from __future__ import annotations

import re
import sqlite3
from decimal import Decimal
from typing import Any

from frostline import billing, webui_pages
from frostline.billing_invoices import (
    generate_invoice,
    issue_invoice,
    list_invoices,
    void_invoice,
)
from frostline.errors import ValidationError
from frostline.money import parse_cents

Record = dict[str, Any]
Form = dict[str, str]

_PERCENT_RE = re.compile(r"^\d{1,3}(?:\.\d{1,2})?$")


def _esc(value: object) -> str:
    return webui_pages.esc(value)


def _money_field(form: Form, name: str, label: str) -> int:
    """One price the operator typed, in exact cents; blank is refused."""
    raw = form.get(name, "").strip()
    if not raw:
        raise ValidationError(
            f"{label} is blank; type the price from your price list "
            "(0 if that charge does not apply) instead of leaving it empty"
        )
    cents = parse_cents(raw, field=label)
    if cents < 0:
        raise ValidationError(f"{label} cannot be negative, got {raw!r}")
    return cents


def _tax_bps_field(form: Form) -> int:
    """Tax percentage the operator typed, as exact basis points."""
    raw = form.get("tax_percent", "").strip().removesuffix("%").strip()
    if not raw:
        raise ValidationError(
            "tax percent is blank; type the tax rate that applies "
            "(0 if no tax applies) instead of leaving it empty"
        )
    if not _PERCENT_RE.match(raw):
        raise ValidationError(f"tax percent must be a percentage like 10 or 8.75, got {raw!r}")
    bps = int(Decimal(raw) * 100)
    if bps > 10000:
        raise ValidationError(f"tax percent cannot exceed 100, got {raw!r}")
    return bps


def _percent_display(bps: object) -> str:
    if bps is None:
        return "by tax jurisdiction"
    value = int(str(bps))
    return f"{value // 100}.{value % 100:02d}%"


def _optional_rate_card_id(form: Form) -> int | None:
    raw = form.get("rate_card_id", "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"rate card choice is not valid, got {raw!r}") from None


def _period_form_fields(form: Form) -> tuple[str, str, str, int | None]:
    customer_code = form.get("customer_code", "").strip()
    if not customer_code:
        raise ValidationError("choose the customer to bill first")
    period_start = form.get("period_start", "").strip()
    period_end = form.get("period_end", "").strip()
    if not period_start or not period_end:
        raise ValidationError(
            "type both period dates as YYYY-MM-DD, for example 2026-12-01 to 2026-12-31"
        )
    return customer_code, period_start, period_end, _optional_rate_card_id(form)


def handle_rate_card(conn: sqlite3.Connection, form: Form, actor: str) -> str:
    """Create a rate card from typed prices and tax; returns page body."""
    name = form.get("name", "").strip()
    if not name:
        raise ValidationError("give the price list a name, for example 'Standard 2027'")
    effective_from = form.get("effective_from", "").strip()
    if not effective_from:
        raise ValidationError(
            "type the date these prices start as YYYY-MM-DD, for example 2027-01-01"
        )
    customer_code = form.get("customer_code", "").strip() or None
    card = billing.create_rate_card(
        conn,
        name=name,
        effective_from=effective_from,
        effective_to=form.get("effective_to", "").strip() or None,
        customer_code=customer_code,
        storage_cents_per_unit_day=_money_field(form, "storage", "storage price per unit-day"),
        receiving_cents_per_unit=_money_field(form, "receiving", "receiving price per unit"),
        picking_cents_per_unit=_money_field(form, "picking", "picking price per unit"),
        shipping_cents_per_order=_money_field(form, "shipping", "shipping price per order"),
        min_charge_cents=_money_field(form, "min_charge", "minimum charge"),
        tax_rate_bps=_tax_bps_field(form),
        actor=actor,
    )
    scope = f"for customer {card['customer_code']}" if card["customer_code"] else "site default"
    message = (
        f"Price list '{card['name']}' ({scope}) saved from {card['effective_from']}. "
        "Preview a period below to see what it charges."
    )
    return billing_page(conn, message=message)


def handle_preview(conn: sqlite3.Connection, form: Form) -> str:
    """Price a customer period without saving; returns page body."""
    customer_code, period_start, period_end, rate_card_id = _period_form_fields(form)
    preview = billing.preview_charges(
        conn,
        customer_code=customer_code,
        period_start=period_start,
        period_end=period_end,
        rate_card_id=rate_card_id,
    )
    return billing_page(conn, preview=preview, form=form)


def handle_generate(conn: sqlite3.Connection, form: Form, actor: str) -> Record:
    """Create the draft invoice for the previewed period.

    Returns the invoice dict; the caller renders the existing
    invoice page, where the draft can then be issued below.
    """
    customer_code, period_start, period_end, rate_card_id = _period_form_fields(form)
    return generate_invoice(
        conn,
        customer_code=customer_code,
        period_start=period_start,
        period_end=period_end,
        rate_card_id=rate_card_id,
        actor=actor,
    )


def handle_issue(conn: sqlite3.Connection, form: Form, actor: str) -> Record:
    """Issue one draft invoice; returns the issued invoice dict."""
    number = form.get("number", "").strip()
    if not number:
        raise ValidationError("choose the draft invoice to issue first")
    return issue_invoice(conn, number, actor=actor)


def handle_void(conn: sqlite3.Connection, form: Form, actor: str) -> Record:
    """Void one unpaid invoice; returns the voided invoice dict.

    This is the way out when a draft was made for the wrong period:
    void it here, then preview and bill the right period. Paid or
    part-paid invoices are refused by the same service the CLI
    calls, so money already received keeps its refund trail.
    """
    number = form.get("number", "").strip()
    if not number:
        raise ValidationError("choose the invoice to void first")
    return void_invoice(conn, number, actor=actor)


def _customers(conn: sqlite3.Connection) -> list[Record]:
    rows = conn.execute("SELECT code, name FROM customers ORDER BY code").fetchall()
    return [dict(row) for row in rows]


def _rate_card_rows(conn: sqlite3.Connection) -> list[list[object]]:
    return [
        [
            card.get("name", ""),
            card.get("customer_code") or "site default",
            f"{card.get('effective_from', '')} to {card.get('effective_to') or 'open'}",
            webui_pages.money(card.get("storage_cents_per_unit_day")),
            webui_pages.money(card.get("receiving_cents_per_unit")),
            webui_pages.money(card.get("picking_cents_per_unit")),
            webui_pages.money(card.get("shipping_cents_per_order")),
            webui_pages.money(card.get("min_charge_cents")),
            _percent_display(card.get("tax_rate_bps")),
            "active" if card.get("active") else "inactive",
        ]
        for card in billing.list_rate_cards(conn)
    ]


def _preview_section(preview: Record, form: Form) -> str:
    line_rows: list[list[object]] = [
        [
            line.get("kind", ""),
            line.get("description", ""),
            line.get("qty_units", ""),
            webui_pages.money(line.get("unit_cents")),
            webui_pages.money(line.get("amount_cents")),
        ]
        for line in preview.get("lines", [])
    ]
    tax_note = _percent_display(preview.get("tax_rate_bps"))
    if preview.get("tax_exempt"):
        tax_note = "tax exempt"
    hidden = "".join(
        f"<input type='hidden' name='{name}' value='{_esc(form.get(name, ''))}'>"
        for name in ("customer_code", "period_start", "period_end", "rate_card_id")
    )
    if preview.get("estimate"):
        # The period is still open: the preview is an estimate
        # stored until today only, and no draft can be created
        # until the period has finished.
        closing = (
            "<p><strong>Estimate until today "
            f"({_esc(preview.get('estimate_through', ''))}) only.</strong> "
            f"You asked for a period ending "
            f"{_esc(preview.get('requested_period_end', ''))}, which is not "
            "finished yet, so nothing after today is charged here and "
            "nothing is saved. The invoice is made the morning after the "
            "period ends, or bill a finished period ending on or before "
            f"{_esc(preview.get('last_billable_day', ''))}, the last day "
            "that can be billed.</p>"
        )
    else:
        closing = (
            "<p>Nothing is saved yet. If these charges are right, create the "
            "draft invoice; you can still check it before issuing.</p>"
            f"<form method='post' action='/billing/generate'>{webui_pages.token_field()}{hidden}"
            "<button>Create draft invoice</button></form>"
        )
    return (
        f"<h2>Preview for {_esc(preview.get('customer_code', ''))}, "
        f"{_esc(preview.get('period_start', ''))} to {_esc(preview.get('period_end', ''))}</h2>"
        f"<p>Priced by price list '{_esc(preview.get('rate_card_name', ''))}'. "
        f"Storage {_esc(preview.get('unit_days', 0))} unit-days, "
        f"received {_esc(preview.get('receiving_units', 0))} units, "
        f"picked {_esc(preview.get('picking_units', 0))} units, "
        f"shipped {_esc(preview.get('shipped_orders', 0))} orders.<br>"
        f"Subtotal {webui_pages.money(preview.get('subtotal_cents'))}, "
        f"tax ({_esc(tax_note)}) {webui_pages.money(preview.get('tax_cents'))}, "
        f"<strong>total {webui_pages.money(preview.get('total_cents'))}</strong>.</p>"
        "<p>Billing days are counted in UTC and end at midnight UTC.</p>"
        + webui_pages.table(["Kind", "Description", "Units", "Unit price", "Amount"], line_rows)
        + closing
    )


def _draft_section(conn: sqlite3.Connection) -> str:
    drafts = list_invoices(conn, status="draft", limit=50)
    if not drafts:
        return "<h2>Draft invoices</h2><p>No draft invoices waiting to be issued.</p>"
    rows: list[list[object]] = []
    for invoice in drafts:
        number = str(invoice.get("number", ""))
        issue_form = webui_pages.Safe(
            "<form method='post' action='/billing/issue'>"
            + webui_pages.token_field()
            + f"<input type='hidden' name='number' value='{_esc(number)}'>"
            "<button>Issue invoice</button></form>"
        )
        void_form = webui_pages.Safe(
            "<form method='post' action='/billing/void'>"
            + webui_pages.token_field()
            + f"<input type='hidden' name='number' value='{_esc(number)}'>"
            "<button>Void invoice</button></form>"
        )
        rows.append(
            [
                webui_pages.link(f"/invoice?number={_esc(number)}", number),
                invoice.get("customer_code", ""),
                f"{invoice.get('period_start', '')} to {invoice.get('period_end', '')}",
                webui_pages.money(invoice.get("total_cents")),
                issue_form,
                void_form,
            ]
        )
    return (
        "<h2>Draft invoices</h2>"
        "<p>Drafted the wrong period? Void that draft, then preview "
        "and bill the right period above. A voided invoice stays on "
        "record and no longer blocks its period.</p>"
        + webui_pages.table(["Invoice", "Customer", "Period", "Total", "Issue", "Void"], rows)
    )


def billing_page(
    conn: sqlite3.Connection,
    *,
    message: str = "",
    error: str = "",
    preview: Record | None = None,
    form: Form | None = None,
    card_form: Form | None = None,
) -> str:
    """Billing page body: price lists, period preview, draft issuing.

    A refused preview or price list re-renders this page with the
    problem at the top and everything typed still in place, so the
    operator corrects one field instead of retyping the lot.
    """
    form = form or {}
    card_form = card_form or {}

    def card_value(name: str) -> str:
        return _esc(card_form.get(name, ""))

    customers = _customers(conn)
    customer_options = "".join(
        f"<option value='{_esc(c['code'])}'"
        f"{' selected' if form.get('customer_code') == c['code'] else ''}>"
        f"{_esc(c['code'])} - {_esc(c['name'])}</option>"
        for c in customers
    )
    card_options = "<option value=''>Price list in force at period start</option>" + "".join(
        f"<option value='{_esc(card['id'])}'"
        f"{' selected' if form.get('rate_card_id') == str(card['id']) else ''}>"
        f"{_esc(card['name'])} ({_esc(card.get('customer_code') or 'site default')}, "
        f"from {_esc(card.get('effective_from', ''))})</option>"
        for card in billing.list_rate_cards(conn, active_only=True)
    )
    customer_note = (
        ""
        if customers
        else "<p>No customers yet. Add a customer first (Import a file), then bill them here.</p>"
    )
    body = webui_pages.banner(error, error=True) if error else webui_pages.banner(message)
    body += (
        "<h2>Bill a customer for a period</h2>"
        + customer_note
        + "<form method='post' action='/billing/preview'>"
        + webui_pages.token_field()
        + f"<label>Customer <select name='customer_code'>{customer_options}</select></label>"
        + "<label>Period start (YYYY-MM-DD) "
        + f"<input name='period_start' value='{_esc(form.get('period_start', ''))}'></label>"
        + "<label>Period end (YYYY-MM-DD) "
        + f"<input name='period_end' value='{_esc(form.get('period_end', ''))}'></label>"
        + f"<label>Price list <select name='rate_card_id'>{card_options}</select></label>"
        + "<button>Preview charges</button></form>"
    )
    if preview is not None:
        body += _preview_section(preview, form)
    body += _draft_section(conn)
    body += (
        "<h2>Price lists</h2>"
        "<p>Prices and tax below are exactly what was typed in; "
        "Frostline never invents a price.</p>"
        + webui_pages.table(
            [
                "Name",
                "Applies to",
                "Effective",
                "Storage / unit-day",
                "Receiving / unit",
                "Picking / unit",
                "Shipping / order",
                "Minimum",
                "Tax",
                "Status",
            ],
            _rate_card_rows(conn),
        )
        + "<h3>Add a price list</h3>"
        + "<form method='post' action='/billing/rate-card'>"
        + webui_pages.token_field()
        + "<label>Name <input name='name' placeholder='Standard 2027' "
        f"value='{card_value('name')}'></label>" + "<label>Customer code (blank = site default) "
        f"<input name='customer_code' value='{card_value('customer_code')}'></label>"
        + "<label>Prices start (YYYY-MM-DD) "
        f"<input name='effective_from' value='{card_value('effective_from')}'></label>"
        + "<label>Prices end (blank = open-ended) "
        f"<input name='effective_to' value='{card_value('effective_to')}'></label>"
        + "<label>Storage price per unit-day "
        f"<input name='storage' placeholder='0.10' value='{card_value('storage')}'></label>"
        + "<label>Receiving price per unit "
        f"<input name='receiving' placeholder='0.50' value='{card_value('receiving')}'></label>"
        + "<label>Picking price per unit "
        f"<input name='picking' placeholder='0.30' value='{card_value('picking')}'></label>"
        + "<label>Shipping price per order "
        f"<input name='shipping' placeholder='5.00' value='{card_value('shipping')}'></label>"
        + "<label>Minimum charge per invoice (from the contract; "
        "0 if the contract has none) "
        f"<input name='min_charge' placeholder='0' value='{card_value('min_charge')}'></label>"
        + "<label>Tax percent "
        f"<input name='tax_percent' placeholder='10' value='{card_value('tax_percent')}'></label>"
        + "<button>Save price list</button></form>"
    )
    return body
