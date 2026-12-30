"""HTML pages for the local Frostline screen.

Rendering only: every value that reaches a page is escaped here, and
no page decides anything about the warehouse. Actions live in
:mod:`frostline.webui`, which calls the same domain services the
command line uses, so the screen can never do something the CLI
would refuse.
"""

from __future__ import annotations

import html
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

from frostline import webui_security
from frostline.validation import format_temp

Record = dict[str, Any]

# The per-server form token for the request being rendered. The HTTP
# handler sets it before rendering any page, so every POST form the
# screen serves carries the hidden field the POST guard checks,
# without threading a token argument through every renderer.
_FORM_TOKEN: ContextVar[str] = ContextVar("frostline_form_token", default="")


def set_form_token(token: str) -> None:
    """Remember this server's form token for the current request."""
    _FORM_TOKEN.set(token)


def token_field() -> str:
    """Hidden form-token input for one POST form (empty outside a request)."""
    token = _FORM_TOKEN.get()
    return webui_security.form_token_field(token) if token else ""


_STYLE = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:62rem;padding:0 1rem;color:#14202b}
nav a{margin-right:1rem} table{border-collapse:collapse;margin:.6rem 0 1.4rem}
th,td{border:1px solid #b9c6d0;padding:.35rem .6rem;text-align:left}
th{background:#e8f0f5} .error{background:#fdecea;border:1px solid #c0392b;padding:.8rem}
.notice{background:#eaf7ea;border:1px solid #2e7d32;padding:.8rem}
label{display:block;margin:.5rem 0} input,select,textarea{padding:.35rem;min-width:16rem}
button{padding:.45rem 1rem;margin:.3rem .3rem .3rem 0} .warn{color:#b03a2e;font-weight:600}
"""


def esc(value: object) -> str:
    """Escape one value for HTML text or attribute context."""
    return html.escape("" if value is None else str(value), quote=True)


def page(title: str, body: str, *, actor: str) -> str:
    """Wrap page body in the shared shell with navigation."""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{esc(title)} - Frostline</title><style>{_STYLE}</style></head><body>"
        "<header><strong>Frostline cold store</strong> "
        f"<span>operator: {esc(actor)}</span><nav>"
        "<a href='/'>Today</a><a href='/setup'>Set up</a>"
        "<a href='/receive'>Receive goods</a>"
        "<a href='/orders'>Orders</a><a href='/orders/import'>Import orders</a>"
        "<a href='/import'>Import a file</a>"
        "<a href='/temperature-proof'>Temperature proof</a>"
        "<a href='/billing'>Billing</a>"
        "<a href='/invoices'>Invoices</a>"
        "<a href='/payments'>Payments</a></nav></header>"
        f"<main><h1>{esc(title)}</h1>{body}</main></body></html>"
    )


def banner(message: str, *, error: bool = False) -> str:
    """A plain-language result or problem box; empty when no message."""
    if not message:
        return ""
    css = "error" if error else "notice"
    heading = "That did not work" if error else "Done"
    return f"<div class='{css}'><strong>{heading}:</strong> {esc(message)}</div>"


def table(headers: list[str], rows: list[list[object]]) -> str:
    """Render a simple table; cells may carry pre-built safe HTML only
    when the caller built them from escaped parts (links and forms)."""
    head = "".join(f"<th>{esc(header)}</th>" for header in headers)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{cell if isinstance(cell, Safe) else esc(cell)}</td>" for cell in row)
        body_rows.append(f"<tr>{cells}</tr>")
    empty = "" if rows else "<p>Nothing here yet.</p>"
    return f"<table><tr>{head}</tr>{''.join(body_rows)}</table>{empty}"


class Safe(str):
    """HTML already built from escaped parts (links, buttons)."""


def link(href: str, text: str) -> Safe:
    return Safe(f"<a href='{esc(href)}'>{esc(text)}</a>")


def money(cents: object) -> str:
    value = int(str(cents or 0))
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"


def invoice_status_label(invoice: Record) -> str:
    """Status as the operator reads it, naming a part payment.

    The stored status stays ``issued`` (or ``overdue``) until the
    balance reaches zero, so without this a part-paid invoice reads
    exactly like an untouched one.
    """
    status = str(invoice.get("status", ""))
    try:
        paid = int(str(invoice.get("paid_cents") or 0))
        total = int(str(invoice.get("total_cents") or 0))
    except ValueError:
        return status
    if status in ("issued", "overdue") and 0 < paid < total:
        return f"{status} (part-paid)"
    return status


def dashboard(
    *,
    chambers: list[Record],
    excursions: list[Record],
    stock: list[Record],
    orders: list[Record],
    sensors: list[Record],
    quarantine: list[Record] | None = None,
    message: str = "",
    error: bool = False,
    reading_form: dict[str, str] | None = None,
    excursion_form: dict[str, str] | None = None,
) -> str:
    """The start-of-day screen: rooms, alerts, stock, orders, reading form.

    On a refused alert action the submitted form is handed back so
    that alert's note box keeps what the operator typed.
    """
    kept = excursion_form or {}

    def kept_note(row: Record) -> str:
        if kept.get("excursion_id", "").strip() == str(row["id"]):
            return f" value='{esc(kept.get('note', ''))}'"
        return ""

    chamber_rows: list[list[object]] = [
        [
            row["code"],
            row["name"],
            row["kind"],
            f"{format_temp(int(row['temp_min_milli']))} to "
            f"{format_temp(int(row['temp_max_milli']))}",
            row["status"],
        ]
        for row in chambers
    ]
    excursion_rows: list[list[object]] = []
    for row in excursions:
        actions = ""
        if row["status"] == "open":
            actions = (
                "<form method='post' action='/excursion/ack'>"
                + token_field()
                + f"<input type='hidden' name='excursion_id' value='{esc(row['id'])}'>"
                + "<input name='note' placeholder='What you saw (needed)'"
                + f"{kept_note(row)} required>"
                + "<button>I have seen this</button></form>"
            )
        elif row["status"] == "acknowledged":
            actions = (
                "<form method='post' action='/excursion/resolve'>"
                + token_field()
                + f"<input type='hidden' name='excursion_id' value='{esc(row['id'])}'>"
                + "<input name='note' placeholder='What happened'"
                + f"{kept_note(row)} required>"
                + "<button>Resolve</button></form>"
            )
        excursion_rows.append(
            [
                row["id"],
                row["chamber_code"],
                row["severity"],
                row["status"],
                row["started_at"],
                row["ended_at"] or "still out of range",
                Safe(actions),
            ]
        )
    stock_rows: list[list[object]] = [
        [
            row["customer_code"],
            row["sku"],
            row["lot_code"],
            row["expiry_date"] or "no expiry date",
            row["location_code"],
            row["qty_units"],
            row["reserved_units"],
            row["lot_status"],
        ]
        for row in stock
    ]
    order_rows: list[list[object]] = [
        [
            link(f"/order?ref={quote(str(row['reference']))}", str(row["reference"])),
            row["customer_code"],
            row["status"],
            row["requested_ship_at"] or "",
        ]
        for row in orders
    ]
    # Damaged units are quarantined, so they never appear in the
    # available stock above; list them here or the operator cannot
    # see where they went after the receiving confirmation.
    quarantine_rows: list[list[object]] = [
        [
            row["customer_code"],
            row["sku"],
            row["lot_code"],
            row["damaged_units"],
        ]
        for row in (quarantine or [])
    ]
    quarantine_total = sum(int(row["damaged_units"]) for row in (quarantine or []))
    quarantine_section = ""
    if quarantine_rows:
        quarantine_section = (
            f"<h2>Quarantined damaged units ({quarantine_total})</h2>"
            "<p>Recorded damaged on receipt and held in quarantine. "
            "These units are not available stock and are never "
            "allocated to orders.</p>"
            + table(
                ["Customer", "Product", "Lot", "Damaged units"],
                quarantine_rows,
            )
        )
    kept_reading = reading_form or {}
    sensor_options = "".join(
        f"<option value='{esc(row['code'])}'"
        f"{' selected' if kept_reading.get('sensor_code') == row['code'] else ''}>"
        f"{esc(row['code'])} ({esc(row['chamber_code'])})</option>"
        for row in sensors
    )
    setup_hint = ""
    if not chambers:
        setup_hint = (
            "<div class='notice'><strong>New cold store?</strong> "
            "Nothing is set up yet. Start with "
            "<a href='/setup'>Set up your cold store</a>: add a cold room, "
            "a sensor, every storage location, a customer, every product, "
            "and a price list, in that order.</div>"
        )
    return (
        banner(message, error=error)
        + setup_hint
        + "<h2>Temperature alerts needing a person</h2>"
        + table(
            ["#", "Room", "Severity", "Status", "Started", "Ended", "Action"],
            excursion_rows,
        )
        + "<h2>Record a temperature reading</h2>"
        + "<form method='post' action='/reading'>"
        + token_field()
        + f"<label>Sensor <select name='sensor_code'>{sensor_options}</select></label>"
        + "<label>Temperature in Celsius, for example -18.5 "
        + "<input name='temp_c' required inputmode='decimal' "
        + f"value='{esc(kept_reading.get('temp_c', ''))}'></label>"
        + "<label>Recorded at (leave blank for now) "
        + "<input name='recorded_at' placeholder='2027-03-05T09:30:00Z' "
        + f"value='{esc(kept_reading.get('recorded_at', ''))}'></label>"
        + "<button>Record reading</button></form>"
        + "<h2>Cold rooms</h2>"
        + table(["Code", "Name", "Kind", "Allowed range", "Status"], chamber_rows)
        + "<h2>Stock on hand (earliest expiry first)</h2>"
        + table(
            ["Customer", "Product", "Lot", "Expiry", "Location", "Units", "Reserved", "Status"],
            stock_rows,
        )
        + quarantine_section
        + "<h2>Recent orders</h2>"
        + table(["Order", "Customer", "Status", "Ship at"], order_rows)
    )


def receive_form(
    *,
    message: str = "",
    error: bool = False,
    form: dict[str, str] | None = None,
) -> str:
    """One form for a delivery arriving at the door.

    A refused delivery re-renders with everything typed still in
    place, so the operator corrects the one wrong field instead of
    retyping the whole delivery from the paperwork.
    """
    typed = form or {}

    def field(label: str, name: str, attrs: str = "", default: str = "") -> str:
        value = esc(typed.get(name, default))
        return f"<label>{label} <input name='{name}'{attrs} value='{value}'></label>"

    allow_over = " checked" if typed.get("allow_over") == "1" else ""
    return (
        banner(message, error=error)
        + "<p>Fill this in when a truck arrives. Frostline books the delivery, "
        "marks it arrived, puts the good units into the location you name, "
        "quarantines damaged units separately, and completes the receipt. "
        "If anything is wrong, nothing is hidden: you will see the reason "
        "and can correct the form.</p>"
        + "<form method='post' action='/receive'>"
        + token_field()
        + field("Delivery reference", "reference", " required")
        + field("Customer code", "customer_code", " required")
        + field("Product SKU", "sku", " required")
        + field("Lot code", "lot_code", " required")
        + field("Expiry date (YYYY-MM-DD)", "expiry_date", " type='date'")
        + field("Expected units", "expected_qty", " type='number' min='1' required")
        + field("Good units received", "qty", " type='number' min='0' required")
        + field("Damaged units", "damaged_qty", " type='number' min='0'", "0")
        + field("Damage reason (needed if damaged units)", "damage_reason")
        + field("Put good units in location", "location_code", " required")
        + f"<label><input type='checkbox' name='allow_over' value='1'{allow_over} "
        + "style='min-width:auto'> Accept extra units beyond expected "
        + "(tick only if the extra goods are really being accepted; "
        + "otherwise correct Expected units)</label>"
        + field("Dock door", "dock_door")
        + "<button>Receive this delivery</button></form>"
    )


def orders_page(
    *,
    orders: list[Record],
    message: str = "",
    error: bool = False,
    form: dict[str, str] | None = None,
) -> str:
    """Orders list with the typed-order form.

    A refused typed order re-renders with everything typed still
    in place, so the operator corrects the one wrong field
    instead of retyping the whole order.
    """
    typed = form or {}
    rows: list[list[object]] = [
        [
            link(f"/order?ref={quote(str(row['reference']))}", str(row["reference"])),
            row["customer_code"],
            row["status"],
            row["requested_ship_at"] or "",
            row["carrier"] or "",
        ]
        for row in orders
    ]
    return (
        banner(message, error=error)
        + "<h2>New order</h2><form method='post' action='/orders'>"
        + token_field()
        + "<label>Order reference <input name='reference' required"
        + f" value='{esc(typed.get('reference', ''))}'></label>"
        + "<label>Customer code <input name='customer_code' required"
        + f" value='{esc(typed.get('customer_code', ''))}'></label>"
        + "<label>Product SKU <input name='sku' required"
        + f" value='{esc(typed.get('sku', ''))}'></label>"
        + "<label>Units <input name='qty' type='number' min='1' required"
        + f" value='{esc(typed.get('qty', ''))}'></label>"
        + "<label>Carrier <input name='carrier'"
        + f" value='{esc(typed.get('carrier', ''))}'></label>"
        + "<button>Create draft order</button></form>"
        + "<h2>Orders</h2>"
        + table(["Order", "Customer", "Status", "Ship at", "Carrier"], rows)
    )


def order_page(*, order: Record, message: str = "", error: bool = False) -> str:
    """One order with its FEFO allocations and the next-step buttons."""
    line_rows: list[list[object]] = []
    allocations: list[Record] = []
    for line in order.get("lines", []):
        line_rows.append(
            [
                line.get("sku", ""),
                line.get("qty_ordered", ""),
                line.get("qty_reserved", ""),
                line.get("qty_picked", ""),
                line.get("qty_short", ""),
            ]
        )
        allocations.extend(line.get("allocations", []))
    # Reservation is earliest-expiry first, but this table is the
    # picker's walk list: list it in warehouse-walk order (room,
    # aisle, rack, level, position, then location code) so each
    # aisle is walked once, as the command line pick list does.
    allocations.sort(
        key=lambda alloc: tuple(
            str(alloc.get(field) or "")
            for field in (
                "chamber_code",
                "aisle",
                "rack",
                "level",
                "position",
                "location_code",
            )
        )
    )
    allocation_rows: list[list[object]] = [
        [
            alloc.get("sku", ""),
            alloc.get("lot_code", ""),
            alloc.get("expiry_date") or "no expiry date",
            alloc.get("location_code", ""),
            alloc.get("chamber_code", ""),
            alloc.get("qty_units", ""),
            alloc.get("status", ""),
        ]
        for alloc in allocations
    ]
    reference = esc(order.get("reference", ""))
    # Only the button for the order's current state: a draft cannot
    # be picked, a shipped order cannot be packed again.
    next_step = {
        "draft": ("confirm", "Confirm and reserve earliest-expiry stock (FEFO)"),
        "confirmed": ("pick", "Pick everything reserved"),
        "picking": ("pack", "Pack"),
        "packed": ("ship", "Ship"),
    }.get(str(order.get("status", "")))
    buttons = ""
    for action, label in (next_step,) if next_step else ():
        # Shipping is when the driver hands over the tracking number;
        # give it (and the carrier, prefilled from the order) a field
        # on the same form instead of losing it.
        ship_fields = ""
        if action == "ship":
            ship_fields = (
                f"<label>Carrier (needed to ship) <input name='carrier' required "
                f"value='{esc(order.get('carrier') or '')}'></label>"
                "<label>Tracking number (needed to ship) "
                "<input name='tracking' required "
                "placeholder='from the driver, e.g. CH-5520'></label>"
            )
        buttons += (
            "<form method='post' action='/order/action' style='display:inline'>"
            + token_field()
            + f"<input type='hidden' name='reference' value='{reference}'>"
            f"<input type='hidden' name='action' value='{action}'>"
            + ship_fields
            + f"<button>{esc(label)}</button></form>"
        )
    shipped_with = ""
    if (
        order.get("carrier")
        or order.get("tracking")
        or order.get("status")
        in (
            "shipped",
            "delivered",
        )
    ):
        # Show both halves of the handover, naming a missing one
        # instead of hiding the half that was recorded.
        carrier = esc(order.get("carrier") or "not recorded")
        tracking = esc(order.get("tracking") or "not recorded")
        shipped_with = f"<p>Carrier {carrier} - tracking <strong>{tracking}</strong></p>"
    return (
        banner(message, error=error)
        + f"<p>Customer {esc(order.get('customer_code', ''))} - "
        + f"status <strong>{esc(order.get('status', ''))}</strong></p>"
        + shipped_with
        + buttons
        + "<h2>Lines</h2>"
        + table(["Product", "Ordered", "Reserved", "Picked", "Short"], line_rows)
        + "<h2>Reserved lots in warehouse-walk order</h2>"
        + "<p>Earliest-expiry stock was reserved first; walk this "
        "list top to bottom so each aisle is walked once.</p>"
        + table(
            ["Product", "Lot", "Expiry", "Location", "Room", "Units", "Status"],
            allocation_rows,
        )
    )


def import_page(
    *,
    entities: tuple[str, ...],
    summary: Record | None = None,
    message: str = "",
    error: bool = False,
) -> str:
    """CSV upload with check-first default and per-row error guidance."""
    # After a check, keep what the operator stated selected: fixing
    # the file and checking again must not mean restating the file
    # kind, entry kind, and reference -- or ticking Apply on a form
    # that silently reset to the first file kind.
    chosen_entity = str(summary.get("entity", "")) if summary else ""
    chosen_kind = str(summary.get("entry_kind", "")) if summary else ""
    chosen_reference = str(summary.get("authorization_number", "")) if summary else ""
    options = "".join(
        f"<option value='{esc(name)}'"
        f"{' selected' if name == chosen_entity else ''}>{esc(name)}</option>"
        for name in entities
    )
    result = ""
    if summary is not None:
        errors = summary.get("errors", [])
        error_rows: list[list[object]] = [
            [
                entry.get("line", entry.get("row", "")),
                entry.get("error", ""),
                entry.get("guidance", ""),
            ]
            for entry in errors
        ]
        if summary.get("applied"):
            counts = (
                f"{esc(summary.get('created', 0))} created, "
                f"{esc(summary.get('updated', 0))} updated, "
                f"{esc(summary.get('skipped', 0))} skipped, "
            )
            applied = "applied to the warehouse"
        else:
            counts = "check only: nothing was created, "
            applied = "not applied"
        stated = ""
        if summary.get("entity") == "stock":
            stated = (
                f"<p>Stated as {esc(summary.get('entry_kind', ''))}"
                + (
                    f" under reference {esc(summary.get('authorization_number', ''))}"
                    if summary.get("authorization_number")
                    else ""
                )
                + (", with receiving fees charged" if summary.get("charge_receiving") else "")
                + ".</p>"
            )
        warnings = "".join(
            f"<p>Warning: {esc(warning)}.</p>" for warning in summary.get("warnings", [])
        )
        if (
            summary.get("applied")
            and errors
            and summary.get("entity") == "stock"
            and summary.get("entry_kind") == "receiving"
        ):
            # Applying the good rows spends the authorization: the
            # corrected file cannot reuse it, so say so while the
            # operator can still see which rows remain.
            warnings += (
                f"<p>Warning: reference "
                f"{esc(summary.get('authorization_number', ''))} is now spent -- "
                "an authorization number can be received only once, so the "
                "corrected file cannot be imported under it again. Receive "
                "only the remaining rows, under a new authorization number "
                "from the delivery paperwork.</p>"
            )
        result = (
            f"<h2>Result for {esc(summary.get('entity', ''))}</h2>"
            + stated
            + f"<p>{esc(summary.get('total_rows', 0))} rows read, "
            + counts
            + f"{len(errors)} row(s) with problems. This import was {applied}.</p>"
            + warnings
            + table(["CSV line", "Problem", "How to fix it"], error_rows)
        )
    return (
        banner(message, error=error)
        # The result first: after pressing Check the page reloads at
        # the top, and the problems are what the operator came for.
        + result
        + "<p>Upload a CSV file from a spreadsheet. Frostline checks every row "
        "first and tells you the line number of each problem. Nothing is "
        "changed unless you choose to apply it.</p>"
        + "<form method='post' action='/import' enctype='multipart/form-data'>"
        + token_field()
        + f"<label>What is in the file? <select name='entity'>{options}</select></label>"
        + "<fieldset><legend>Stock files only: say what this file is</legend>"
        + "<label>Entry kind <select name='entry_kind'>"
        + "<option value=''>Choose for a stock file</option>"
        + "<option value='receiving'"
        + (" selected" if chosen_kind == "receiving" else "")
        + ">Receiving: a delivery</option>"
        + "<option value='opening'"
        + (" selected" if chosen_kind == "opening" else "")
        + ">Opening balance</option>"
        + "</select></label>"
        + "<label>Reference / authorization number "
        + f"<input name='reference' value='{esc(chosen_reference)}' "
        + "autocomplete='off'></label>"
        + "<p>For a delivery, the reference is the authorization number on "
        + "its paperwork; it can be received only once. For opening balance, "
        + "name the reference the opening stock is booked under.</p>"
        + "<label><input type='checkbox' name='charge_receiving' value='1' "
        + ("checked " if summary and summary.get("charge_receiving") else "")
        + "style='min-width:auto'> Charge receiving fees for this opening "
        + "balance (opening balance only)</label></fieldset>"
        + "<label>CSV file <input type='file' name='csv_file' accept='.csv,text/csv'></label>"
        + "<label>Or paste the CSV here <textarea name='csv_text' rows='8' cols='70'>"
        + "</textarea></label>"
        + "<label><input type='checkbox' name='apply' value='1' style='min-width:auto'> "
        + "Apply the good rows (leave unticked to only check the file)</label>"
        + "<button>Check / import file</button></form>"
    )


def invoices_page(*, invoices: list[Record]) -> str:
    rows: list[list[object]] = [
        [
            link(
                f"/invoice?number={quote(str(row.get('number', '')))}", str(row.get("number", ""))
            ),
            row.get("customer_code", ""),
            invoice_status_label(row),
            f"{row.get('period_start', '')} to {row.get('period_end', '')}",
            money(row.get("total_cents")),
            money(row.get("paid_cents")),
        ]
        for row in invoices
    ]
    return "<h2>Invoices</h2>" + table(
        ["Invoice", "Customer", "Status", "Period", "Total", "Paid"], rows
    )


def invoice_page(*, invoice: Record) -> str:
    line_rows: list[list[object]] = [
        [
            line.get("kind", ""),
            line.get("description", ""),
            line.get("qty_units", ""),
            money(line.get("unit_cents")),
            money(line.get("amount_cents")),
        ]
        for line in invoice.get("lines", [])
    ]
    due = str(invoice.get("due_at") or "")
    due_line = f"Issued {esc(str(invoice.get('issued_at') or '')[:10])}, " if due else ""
    if due:
        due_line += f"<strong>payment due {esc(due)}</strong><br>"
    return (
        f"<p>Customer {esc(invoice.get('customer_code', ''))} - "
        f"status <strong>{esc(invoice_status_label(invoice))}</strong><br>"
        f"Period {esc(invoice.get('period_start', ''))} to "
        f"{esc(invoice.get('period_end', ''))}<br>"
        + due_line
        + f"Subtotal {money(invoice.get('subtotal_cents'))}, "
        f"tax {money(invoice.get('tax_cents'))}, "
        f"<strong>total {money(invoice.get('total_cents'))}</strong>, "
        f"paid {money(invoice.get('paid_cents'))}</p>"
        "<p>Billing days are counted in UTC and end at midnight UTC.</p>"
        + table(["Kind", "Description", "Units", "Unit price", "Amount"], line_rows)
        + _issue_form(invoice)
        + _void_form(invoice)
    )


def _issue_form(invoice: Record) -> str:
    """Issue button on a draft, where creating the draft lands you."""
    if invoice.get("status") != "draft":
        return ""
    number = esc(invoice.get("number", ""))
    return (
        "<p>This invoice is still a draft. Check the lines above, then "
        "issue it to send it to the customer.</p>"
        "<form method='post' action='/billing/issue'>"
        + token_field()
        + f"<input type='hidden' name='number' value='{number}'>"
        "<button>Issue invoice</button></form>"
    )


def _void_form(invoice: Record) -> str:
    """Void button on an unpaid invoice, the correction path.

    A draft made for the wrong period blocks billing that period
    again until it is voided, so the way out belongs on the invoice
    itself. Paid or part-paid invoices get no button: money already
    received needs a refund trail, not a void.
    """
    if invoice.get("status") not in ("draft", "issued", "overdue"):
        return ""
    if int(invoice.get("paid_cents") or 0) > 0:
        return ""
    number = esc(invoice.get("number", ""))
    return (
        "<p>Wrong period or wrong charges? Void this invoice, then "
        "bill the period again from the Billing page. The voided "
        "invoice stays on record.</p>"
        "<form method='post' action='/billing/void'>"
        + token_field()
        + f"<input type='hidden' name='number' value='{number}'>"
        "<button>Void invoice</button></form>"
    )
