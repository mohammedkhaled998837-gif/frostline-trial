"""HTML pages for the local Frostline screen.

Rendering only: every value that reaches a page is escaped here, and
no page decides anything about the warehouse. Actions live in
:mod:`frostline.webui`, which calls the same domain services the
command line uses, so the screen can never do something the CLI
would refuse.

The shared shell and helpers live in
:mod:`frostline.webui_pages_common`, and the file-import and
invoice pages in :mod:`frostline.webui_pages_import_billing`; both
are re-exported here so callers keep one entry point. This module
holds the today, receiving, and orders screens.
"""

from __future__ import annotations

from urllib.parse import quote

from frostline.validation import format_temp
from frostline.webui_pages_common import (
    Record,
    Safe,
    banner,
    esc,
    invoice_status_label,
    link,
    money,
    page,
    set_form_token,
    table,
    token_field,
)
from frostline.webui_pages_import_billing import import_page, invoice_page, invoices_page

__all__ = [
    "Record",
    "Safe",
    "banner",
    "dashboard",
    "esc",
    "import_page",
    "invoice_page",
    "invoice_status_label",
    "invoices_page",
    "link",
    "money",
    "order_page",
    "orders_page",
    "page",
    "receive_form",
    "set_form_token",
    "table",
    "token_field",
]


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
