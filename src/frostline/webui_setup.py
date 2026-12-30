"""First-run setup for the operator screen.

A fresh database has no cold room, sensor, location, customer,
product, or price list, so every other screen is unusable until
those exist. This module renders one guided setup page with a form
per record, in the order a new site needs them, and handles its
posts by calling the same domain services as the command line.

Nothing is pre-filled with an invented value: temperature limits,
billing terms, and prices are typed by the operator from their own
site rules and customer contract, and a blank required field is an
error shown in plain language, never a silent guess. Optional
fields say what blank means next to the box.

Wiring (done by :mod:`frostline.webui`): ``GET /setup`` sends
``webui_pages.page("Set up your cold store", setup_page(conn),
actor=actor)`` and ``POST /setup`` sends the same shell around
``handle_setup_post(conn, form, actor=actor)``. Both functions
return a page body, not a full document, matching the other
``webui_pages`` renderers. Domain refusals are caught here and
re-rendered on the setup page, so the operator stays where they
were and can correct the form.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal, InvalidOperation

from frostline import webui_pages
from frostline.billing_rates import create_rate_card
from frostline.catalog import TEMP_CLASSES, create_customer, create_product
from frostline.chambers_common import CHAMBER_KINDS
from frostline.chambers_registry import create_chamber
from frostline.chambers_sensors import add_sensor
from frostline.errors import FrostlineError, ValidationError
from frostline.locations import LOCATION_KINDS, create_location
from frostline.money import parse_cents
from frostline.validation import parse_temp_milli

__all__ = ["handle_setup_post", "setup_page"]

Form = dict[str, str]

# (table, step label) in the order a new site creates them.
_STEPS = (
    ("chambers", "Cold room"),
    ("sensors", "Temperature sensor"),
    ("locations", "Storage location"),
    ("customers", "Customer"),
    ("products", "Product"),
    ("rate_cards", "Price list (rate card)"),
)


def _codes(conn: sqlite3.Connection, sql: str) -> list[str]:
    return [str(row[0]) for row in conn.execute(sql).fetchall()]


def _field(form: Form, name: str, label: str) -> str:
    value = form.get(name, "").strip()
    if not value:
        raise ValidationError(f"{label} is required; type it in and try again")
    return value


def _int_field(form: Form, name: str, label: str, *, required: bool = True) -> int:
    raw = form.get(name, "").strip()
    if not raw:
        if required:
            raise ValidationError(f"{label} is required; type it in and try again")
        return 0
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{label} must be a whole number, got {raw!r}") from None


def _money_field(form: Form, name: str, label: str, *, required: bool = True) -> int:
    raw = form.get(name, "").strip()
    if not raw and not required:
        return 0
    if not raw:
        raise ValidationError(f"{label} is required; type the agreed price, or 0 if it is free")
    return parse_cents(raw, field=label)


def _tax_bps(form: Form) -> int:
    raw = _field(form, "tax_percent", "Tax rate percent")
    try:
        percent = Decimal(raw.removesuffix("%").strip())
    except InvalidOperation:
        raise ValidationError(
            f"tax rate percent must be a number like 10 or 8.75, got {raw!r}"
        ) from None
    exponent = percent.as_tuple().exponent
    if not percent.is_finite() or not isinstance(exponent, int) or exponent < -2:
        raise ValidationError(f"tax rate percent supports at most two decimal places, got {raw!r}")
    return int(percent * 100)


def _options(values: tuple[str, ...] | list[str], *, blank: str = "", selected: str = "") -> str:
    head = f"<option value=''>{webui_pages.esc(blank)}</option>" if blank else ""
    return head + "".join(
        f"<option value='{webui_pages.esc(value)}'"
        f"{' selected' if value == selected else ''}>"
        f"{webui_pages.esc(value)}</option>"
        for value in values
    )


def _text(name: str, label: str, *, hint: str = "", value: str = "") -> str:
    note = f" <small>{webui_pages.esc(hint)}</small>" if hint else ""
    shown = f" value='{webui_pages.esc(value)}'" if value else ""
    return f"<label>{webui_pages.esc(label)}{note}<br><input name='{name}'{shown}></label>"


def _select(name: str, label: str, options: str) -> str:
    return f"<label>{webui_pages.esc(label)}<br><select name='{name}'>{options}</select></label>"


def _form(action: str, title: str, fields: str, button: str) -> str:
    return (
        f"<h2>{webui_pages.esc(title)}</h2>"
        f"<form method='post' action='/setup'>"
        f"{webui_pages.token_field()}"
        f"<input type='hidden' name='action' value='{action}'>{fields}"
        f"<button>{webui_pages.esc(button)}</button></form>"
    )


def setup_page(
    conn: sqlite3.Connection,
    *,
    message: str = "",
    error: str = "",
    submitted: Form | None = None,
) -> str:
    """Setup page body: progress checklist plus one form per record.

    On a refusal the submitted form is handed back so its boxes keep
    what the operator typed; field names repeat across the six
    forms, so only the form that was submitted is refilled.
    """
    kept = submitted or {}

    def kept_value(action: str, name: str) -> str:
        return kept.get(name, "") if kept.get("action") == action else ""

    def text(action: str, name: str, label: str, *, hint: str = "") -> str:
        return _text(name, label, hint=hint, value=kept_value(action, name))

    def select(
        action: str,
        name: str,
        label: str,
        values: tuple[str, ...] | list[str],
        *,
        blank: str = "",
    ) -> str:
        options = _options(values, blank=blank, selected=kept_value(action, name))
        return _select(name, label, options)

    counts = {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608
        for table, _label in _STEPS
    }
    chambers = _codes(conn, "SELECT code FROM chambers ORDER BY code")
    customers = _codes(conn, "SELECT code FROM customers ORDER BY code")
    steps = "".join(
        f"<li>{'Done' if counts[table] else 'Not yet'}: {webui_pages.esc(label)}"
        f" ({counts[table]} recorded)</li>"
        for table, label in _STEPS
    )
    if not message and not error and all(counts.values()):
        message = (
            "Setup is complete: check and import the delivery file on the "
            "Import a file page, or type a single delivery on Receive goods."
        )
    parts = [
        webui_pages.banner(error, error=True) if error else webui_pages.banner(message),
        "<p>Work through these in order. Limits and prices come from your "
        "site rules and customer contract; nothing is guessed for you.</p>",
        f"<ol>{steps}</ol>",
        _form(
            "chamber",
            "1. Cold room",
            text(
                "chamber",
                "code",
                "Room code",
                hint="short code you will use everywhere, e.g. FZ1",
            )
            + text("chamber", "name", "Room name")
            + select("chamber", "kind", "Room type", CHAMBER_KINDS, blank="Choose a type")
            + text(
                "chamber",
                "temp_min_c",
                "Coldest allowed, degrees C",
                hint="from your site rules",
            )
            + text("chamber", "temp_max_c", "Warmest allowed, degrees C")
            + text("chamber", "target_c", "Target temperature, degrees C"),
            "Add cold room",
        ),
    ]
    if chambers:
        parts.append(
            _form(
                "sensor",
                "2. Temperature sensor",
                select("sensor", "chamber_code", "Cold room", chambers)
                + text("sensor", "code", "Sensor code", hint="e.g. FZ1-S1")
                + text("sensor", "name", "Sensor name", hint="optional"),
                "Add sensor",
            )
        )
        parts.append(
            _form(
                "location",
                "3. Storage location",
                select("location", "chamber_code", "Cold room", chambers)
                + text("location", "code", "Location code", hint="e.g. A-01-1")
                + select(
                    "location",
                    "kind",
                    "Location type",
                    LOCATION_KINDS,
                    blank="Choose a type",
                )
                + text(
                    "location",
                    "capacity_units",
                    "Capacity in units",
                    hint="optional; blank means no fixed capacity",
                )
                + text("location", "aisle", "Aisle", hint="optional")
                + text("location", "rack", "Rack", hint="optional")
                + text("location", "level", "Level", hint="optional")
                + text("location", "position", "Position", hint="optional"),
                "Add location",
            )
        )
    else:
        parts.append("<p>Add a cold room first; sensors and locations live inside one.</p>")
    parts.append(
        _form(
            "customer",
            "4. Customer",
            text("customer", "code", "Customer code")
            + text("customer", "name", "Customer name")
            + text("customer", "email", "Email", hint="optional")
            + text("customer", "phone", "Phone", hint="optional")
            + text(
                "customer",
                "billing_terms_days",
                "Days to pay an invoice",
                hint="from the customer contract",
            )
            + text(
                "customer",
                "credit_limit",
                "Credit limit",
                hint="optional; blank means no limit set yet",
            ),
            "Add customer",
        )
    )
    if customers:
        parts.append(
            _form(
                "product",
                "5. Product",
                select("product", "customer_code", "Customer", customers)
                + text("product", "sku", "Product code (SKU)")
                + text("product", "name", "Product name")
                + text(
                    "product",
                    "unit",
                    "Unit",
                    hint="what one unit is, e.g. case or pallet",
                )
                + select(
                    "product",
                    "temp_class",
                    "Temperature class",
                    TEMP_CLASSES,
                    blank="Choose a class",
                )
                + text(
                    "product",
                    "allowed_chamber_kinds",
                    "Allowed chamber kinds",
                    hint="from the product specification, e.g. freezer; "
                    "putaway is refused until stated",
                )
                + text(
                    "product",
                    "shelf_life_days",
                    "Standard shelf life in days",
                    hint="optional; blank means expiry comes from delivery paperwork",
                )
                + text(
                    "product",
                    "weight_grams",
                    "Weight of one unit in grams",
                    hint="optional",
                ),
                "Add product",
            )
        )
    else:
        parts.append("<p>Add a customer first; products belong to a customer.</p>")
    parts.append(
        _form(
            "rate_card",
            "6. Price list (rate card)",
            text("rate_card", "name", "Price list name")
            + select(
                "rate_card",
                "customer_code",
                "Customer",
                customers,
                blank="Site default for every customer",
            )
            + text(
                "rate_card",
                "effective_from",
                "Prices apply from",
                hint="date as YYYY-MM-DD",
            )
            + text(
                "rate_card",
                "effective_to",
                "Prices apply until",
                hint="optional; blank means open-ended",
            )
            + text("rate_card", "storage_price", "Storage price per unit per day")
            + text("rate_card", "receiving_price", "Receiving price per unit")
            + text("rate_card", "picking_price", "Picking price per unit")
            + text("rate_card", "shipping_price", "Shipping price per order")
            + text(
                "rate_card",
                "min_charge",
                "Minimum charge per invoice",
                hint="from the contract; 0 if the contract has none",
            )
            + text(
                "rate_card",
                "tax_percent",
                "Tax rate percent",
                hint="e.g. 10 or 8.75; 0 if no tax",
            ),
            "Add price list",
        )
    )
    return "".join(parts)


def _create(conn: sqlite3.Connection, form: Form, actor: str) -> str:
    action = form.get("action", "")
    if action == "chamber":
        room = create_chamber(
            conn,
            code=_field(form, "code", "Room code"),
            name=_field(form, "name", "Room name"),
            kind=_field(form, "kind", "Room type"),
            temp_min_milli=parse_temp_milli(
                _field(form, "temp_min_c", "Coldest allowed"), field="coldest allowed"
            ),
            temp_max_milli=parse_temp_milli(
                _field(form, "temp_max_c", "Warmest allowed"), field="warmest allowed"
            ),
            target_milli=parse_temp_milli(
                _field(form, "target_c", "Target temperature"), field="target temperature"
            ),
            actor=actor,
        )
        return f"Cold room {room['code']} added. Next, add its temperature sensor."
    if action == "sensor":
        sensor = add_sensor(
            conn,
            chamber_code=_field(form, "chamber_code", "Cold room"),
            code=_field(form, "code", "Sensor code"),
            name=form.get("name", "").strip(),
            actor=actor,
        )
        return f"Sensor {sensor['code']} added. Next, add a storage location."
    if action == "location":
        location = create_location(
            conn,
            chamber_code=_field(form, "chamber_code", "Cold room"),
            code=_field(form, "code", "Location code"),
            kind=_field(form, "kind", "Location type"),
            capacity_units=_int_field(form, "capacity_units", "Capacity", required=False),
            aisle=form.get("aisle", ""),
            rack=form.get("rack", ""),
            level=form.get("level", ""),
            position=form.get("position", ""),
            actor=actor,
        )
        return (
            f"Location {location['code']} added. Add another location "
            "here first if your site has more than one, then add a customer."
        )
    if action == "customer":
        customer = create_customer(
            conn,
            code=_field(form, "code", "Customer code"),
            name=_field(form, "name", "Customer name"),
            email=form.get("email", ""),
            phone=form.get("phone", ""),
            billing_terms_days=_int_field(form, "billing_terms_days", "Days to pay an invoice"),
            credit_limit_cents=_money_field(form, "credit_limit", "Credit limit", required=False),
            actor=actor,
        )
        return f"Customer {customer['code']} added. Next, add their product."
    if action == "product":
        product = create_product(
            conn,
            customer_code=_field(form, "customer_code", "Customer"),
            sku=_field(form, "sku", "Product code (SKU)"),
            name=_field(form, "name", "Product name"),
            unit=_field(form, "unit", "Unit"),
            temp_class=_field(form, "temp_class", "Temperature class"),
            allowed_chamber_kinds=form.get("allowed_chamber_kinds", "").strip() or None,
            shelf_life_days=_int_field(
                form, "shelf_life_days", "Standard shelf life", required=False
            ),
            weight_grams=_int_field(form, "weight_grams", "Weight", required=False),
            actor=actor,
        )
        return (
            f"Product {product['sku']} added. Add another product "
            "here first if the customer stores more than one, "
            "then add the price list."
        )
    if action == "rate_card":
        card = create_rate_card(
            conn,
            name=_field(form, "name", "Price list name"),
            customer_code=form.get("customer_code", "").strip() or None,
            effective_from=_field(form, "effective_from", "Prices apply from"),
            effective_to=form.get("effective_to", "").strip() or None,
            storage_cents_per_unit_day=_money_field(form, "storage_price", "Storage price"),
            receiving_cents_per_unit=_money_field(form, "receiving_price", "Receiving price"),
            picking_cents_per_unit=_money_field(form, "picking_price", "Picking price"),
            shipping_cents_per_order=_money_field(form, "shipping_price", "Shipping price"),
            min_charge_cents=_money_field(form, "min_charge", "Minimum charge"),
            tax_rate_bps=_tax_bps(form),
            actor=actor,
        )
        return (
            f"Price list {card['name']} added. Setup is complete: "
            "check and import the delivery file on the Import a file page, "
            "or type a single delivery on Receive goods."
        )
    raise ValidationError(f"unknown setup action {action!r}; reload the setup page and retry")


def handle_setup_post(conn: sqlite3.Connection, form: Form, *, actor: str = "operator") -> str:
    """Handle one setup form post; returns the setup page body.

    Success and refusal both re-render the setup page (with the
    checklist updated, or the plain-language problem at the top),
    so the operator never loses their place on a fresh database.
    """
    try:
        message = _create(conn, form, actor)
    except FrostlineError as exc:
        return setup_page(
            conn,
            error=f"{exc} Nothing was saved; correct the form and try again.",
            submitted=form,
        )
    return setup_page(conn, message=message)
