"""Form actions for the local Frostline screen.

Each function here backs one screen form or page body and calls
the same domain services as the command line, so the screen can
never do something the CLI would refuse. The HTTP handler and
server live in :mod:`frostline.webui`, which re-exports these
actions; routing stays there.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import (
    chambers_monitoring,
    db,
    orders,
    receiving,
    transfer,
    webui_orders_cancel,
    webui_pages,
)
from frostline.errors import ValidationError
from frostline.import_text import decode_import_bytes
from frostline.orders_fulfilment import pick_list
from frostline.orders_picking import pick_allocation
from frostline.orders_reports import list_orders
from frostline.orders_shipping import pack_order, ship_order

Record = dict[str, Any]

__all__ = [
    "Record",
    "_dashboard_body",
    "_dashboard_data",
    "_decode_strict",
    "_excursion_action",
    "_guidance",
    "_import",
    "_int_field",
    "_order_action",
    "_order_body",
    "_parse_multipart",
    "_reading_message",
    "_receive",
    "_rows",
]


def _rows(conn: sqlite3.Connection, sql: str) -> list[Record]:
    return [dict(row) for row in conn.execute(sql).fetchall()]


def _dashboard_data(conn: sqlite3.Connection) -> dict[str, list[Record]]:
    return {
        "chambers": _rows(conn, "SELECT * FROM chambers ORDER BY code"),
        "excursions": _rows(
            conn,
            "SELECT e.*, c.code AS chamber_code FROM excursions e "
            "JOIN chambers c ON c.id = e.chamber_id "
            "WHERE e.status != 'resolved' ORDER BY e.started_at DESC LIMIT 50",
        ),
        "stock": _rows(
            conn,
            "SELECT cu.code AS customer_code, p.sku, l.lot_code, l.expiry_date, "
            "l.status AS lot_status, loc.code AS location_code, "
            "s.qty_units, s.reserved_units FROM stock s "
            "JOIN lots l ON l.id = s.lot_id JOIN products p ON p.id = l.product_id "
            "JOIN customers cu ON cu.id = p.customer_id "
            "JOIN locations loc ON loc.id = s.location_id "
            "WHERE s.qty_units > 0 "
            "ORDER BY (l.expiry_date = ''), l.expiry_date, l.lot_code LIMIT 200",
        ),
        "quarantine": _rows(
            conn,
            "SELECT cu.code AS customer_code, p.sku, rl.lot_code, "
            "SUM(rl.damaged_qty) AS damaged_units FROM receipt_lines rl "
            "JOIN receipts r ON r.id = rl.receipt_id "
            "JOIN products p ON p.id = rl.product_id "
            "JOIN customers cu ON cu.id = r.customer_id "
            "WHERE rl.damaged_qty > 0 "
            "GROUP BY cu.code, p.sku, rl.lot_code "
            "ORDER BY cu.code, p.sku, rl.lot_code LIMIT 200",
        ),
        "orders": list_orders(conn, limit=20),
        "sensors": _rows(
            conn,
            "SELECT s.code, c.code AS chamber_code FROM sensors s "
            "JOIN chambers c ON c.id = s.chamber_id "
            "WHERE s.status = 'active' ORDER BY s.code",
        ),
    }


def _dashboard_body(
    conn: sqlite3.Connection,
    message: str = "",
    *,
    error: bool = False,
    reading_form: dict[str, str] | None = None,
    excursion_form: dict[str, str] | None = None,
) -> str:
    data = _dashboard_data(conn)
    return webui_pages.dashboard(
        chambers=data["chambers"],
        excursions=data["excursions"],
        stock=data["stock"],
        quarantine=data["quarantine"],
        orders=data["orders"],
        sensors=data["sensors"],
        message=message,
        error=error,
        reading_form=reading_form,
        excursion_form=excursion_form,
    )


def _order_body(order: Record, message: str = "") -> str:
    """Order page body plus the cancel button when the state allows it."""
    return webui_pages.order_page(order=order, message=message) + webui_orders_cancel.button_html(
        order
    )


def _int_field(form: dict[str, str], name: str, *, default: int | None = None) -> int:
    raw = form.get(name, "").strip()
    if not raw and default is not None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{name} must be a whole number, got {raw!r}") from None


def _receive(conn: sqlite3.Connection, form: dict[str, str], actor: str) -> str:
    reference = form.get("reference", "").strip()
    expected = _int_field(form, "expected_qty")
    qty = _int_field(form, "qty")
    damaged = _int_field(form, "damaged_qty", default=0)
    allow_over = form.get("allow_over") == "1"
    if damaged > 0 and not form.get("damage_reason", "").strip():
        raise ValidationError(
            f"{damaged} damaged unit(s) need a damage reason: fill in "
            "the Damage reason field (for example 'crushed corner') "
            "and submit again; nothing was booked"
        )
    # Check the counted total before booking anything: this form
    # books, arrives, and receives in one submit, so a refusal
    # after booking would spend the delivery reference and the
    # corrected form could not be sent again under it.
    if qty + damaged > expected and not allow_over:
        raise ValidationError(
            f"delivery {reference or '(no reference)'}: {qty} good + "
            f"{damaged} damaged = {qty + damaged} units, more than the "
            f"{expected} expected. Nothing was booked, so the same "
            "reference can be used again: correct the Expected units "
            "field if the paperwork was wrong, or tick 'Accept extra "
            "units beyond expected' if the extra goods are really "
            "being accepted, then submit again"
        )
    # One press, one transaction: booking, arrival, start, the
    # receive itself, and completion all land or none of them do.
    # A refusal at any step (unknown putaway place, a known lot
    # with a different expiry, damaged units that cannot count)
    # rolls the booking back too, so the delivery reference is
    # not spent and the corrected form enters under it first try.
    # Each service joins this outer transaction instead of
    # committing its own step (see db.transaction).
    with db.transaction(conn):
        receipt = receiving.create_receipt(
            conn,
            reference=reference,
            customer_code=form.get("customer_code", ""),
            dock_door=form.get("dock_door", ""),
            lines=(
                receiving.ReceiptLineInput(
                    sku=form.get("sku", ""),
                    lot_code=form.get("lot_code", ""),
                    expected_qty=expected,
                    expiry_date=form.get("expiry_date", ""),
                ),
            ),
            actor=actor,
        )
        line_id = int(receipt["lines"][0]["id"])
        receiving.arrive_receipt(conn, reference=reference, actor=actor)
        receiving.start_receiving(conn, reference=reference, actor=actor)
        receiving.receive_line(
            conn,
            reference=reference,
            line_id=line_id,
            qty=qty,
            damaged_qty=damaged,
            location_code=form.get("location_code", "") or None,
            damage_reason=form.get("damage_reason", ""),
            allow_over=allow_over,
            actor=actor,
        )
        short = qty + damaged < expected
        receiving.complete_receipt(
            conn,
            reference=reference,
            short_close=short,
            note="short delivery recorded on the web screen" if short else "",
            actor=actor,
        )
    note = f" ({damaged} damaged units quarantined separately)" if damaged else ""
    message = f"Delivery {reference} received: {qty} good units put away{note}."
    if not form.get("expiry_date", "").strip():
        # Same warning the Import-a-file path gives for undated lots:
        # a blank expiry here is recorded as no expiry date, so say
        # so while the operator can still spot a date left blank by
        # accident instead of on purpose.
        lot_code = form.get("lot_code", "").strip()
        message += (
            f" Warning: lot {lot_code} was recorded with no expiry date; "
            "check the Expiry date field was left blank on purpose and "
            "not by accident."
        )
    return message


def _reading_message(result: Record) -> str:
    """Plain-language confirmation for one recorded reading.

    Names the value, sensor, and time the operator just typed and
    says whether it sits inside the room's allowed range, so the
    morning check can be signed off from this message alone.
    """
    recorded = (
        f"Reading {result.get('temp', '')} on sensor "
        f"{result.get('sensor_code', '')} at "
        f"{result.get('recorded_at', '')} recorded"
    )
    if result.get("duplicate"):
        return (
            f"{recorded} already -- the same reading was already on "
            "record, so nothing was added twice."
        )
    if str(result.get("excursion_action", "none")) == "opened":
        return (
            f"{recorded}. It is outside the allowed range and opened "
            "a temperature alert below; a person must acknowledge it."
        )
    if result.get("in_range"):
        return (
            f"{recorded}: inside the allowed range for "
            f"{result.get('chamber_code', '')}, no temperature alert."
        )
    return (
        f"{recorded}: outside the allowed range for "
        f"{result.get('chamber_code', '')}; see the temperature "
        "alerts below."
    )


def _excursion_action(conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str) -> str:
    """Acknowledge (note required on screen) or resolve one alert."""
    excursion_id = _int_field(form, "excursion_id")
    if path.endswith("/ack"):
        if not form.get("note", "").strip():
            raise ValidationError(
                f"alert {excursion_id} needs a note saying what "
                "you saw before it can be acknowledged; write "
                "it in the note field and press 'I have seen "
                "this' again"
            )
        chambers_monitoring.acknowledge_excursion(
            conn, excursion_id, actor=actor, note=form.get("note", "")
        )
        return f"Alert {excursion_id} acknowledged by {actor}."
    chambers_monitoring.resolve_excursion(
        conn, excursion_id, actor=actor, note=form.get("note", "")
    )
    return f"Alert {excursion_id} resolved."


def _order_action(conn: sqlite3.Connection, form: dict[str, str], actor: str) -> str:
    reference = form.get("reference", "").strip()
    action = form.get("action", "")
    if action == "confirm":
        orders.confirm_order(conn, reference, actor=actor)
        return f"Order {reference} confirmed; earliest-expiry lots are reserved below."
    if action == "pick":
        picks = pick_list(conn, reference)
        if not picks:
            raise ValidationError(
                f"order {reference} has nothing reserved to pick; confirm it first"
            )
        # One press, one transaction: picking every reserved
        # allocation lands whole or not at all, so a refusal on
        # a later allocation (its lot quarantined after
        # confirmation) does not leave earlier picks picked
        # under a message saying nothing changed.
        with db.transaction(conn):
            for entry in picks:
                pick_allocation(
                    conn, reference, allocation_id=int(entry["allocation_id"]), actor=actor
                )
        return f"Order {reference} picked from the reserved lots below."
    if action == "pack":
        pack_order(conn, reference, actor=actor)
        return f"Order {reference} packed."
    if action == "ship":
        carrier = form.get("carrier", "").strip()
        tracking = form.get("tracking", "").strip()
        # The shipped order must carry who took it and under what
        # tracking number; a blank field here used to ship silently
        # and leave nothing to show back on the order page.
        if not carrier or not tracking:
            missing = "carrier" if not carrier else "tracking number"
            raise ValidationError(
                f"order {reference} cannot ship without a {missing}: "
                "fill in both the Carrier and Tracking number fields "
                "from the driver's paperwork and press Ship again; "
                "nothing was shipped"
            )
        ship_order(
            conn,
            reference,
            carrier=carrier,
            tracking=tracking,
            actor=actor,
        )
        return f"Order {reference} shipped with {carrier}, tracking {tracking} recorded."
    raise ValidationError(f"unknown order action {action!r}")


def _guidance(error: str) -> str:
    """Plain-language correction hint for one import row problem."""
    lowered = error.lower()
    if "not found" in lowered:
        hint = "Check the code spelling, or add that record first, then import again."
    elif "duplicate stock row" in lowered or "repeats row" in lowered:
        hint = (
            "This line is pasted twice in the file itself; nothing is "
            "recorded yet. Delete the repeated line and check again -- "
            "keeping both would double-count the quantity."
        )
    elif "already exists" in lowered or "duplicate" in lowered:
        hint = "This row repeats something already recorded; remove the repeat or correct it."
    elif "date" in lowered or "timestamp" in lowered:
        hint = "Write dates as YYYY-MM-DD, for example 2027-03-05."
    elif "whole number" in lowered or "integer" in lowered or "qty" in lowered:
        hint = "Quantities must be whole numbers with no commas or decimals."
    elif "required" in lowered or "empty" in lowered or "missing" in lowered:
        hint = "Fill in the missing value on this line; blank cells are not guessed."
    else:
        hint = "Correct this line in the spreadsheet and import the file again."
    return hint


def _import(conn: sqlite3.Connection, form: dict[str, str], actor: str) -> Record:
    text = form.get("csv_text", "")
    if not text.strip():
        raise ValidationError("choose a CSV file or paste the CSV text first")
    apply_rows = form.get("apply") == "1"
    summary = transfer.import_csv(
        conn,
        form.get("entity", ""),
        text,
        actor=actor,
        dry_run=not apply_rows,
        # A stock file states what it is on the form: a receiving
        # under its authorization number, or opening balance with
        # its reference. Nothing is guessed when left blank; the
        # domain refuses and the problem page says what to choose.
        entry_kind=form.get("entry_kind", ""),
        authorization_number=form.get("reference", ""),
        charge_receiving=form.get("charge_receiving") == "1",
        # Checking must list every problem in the file, not stop at
        # the first; dry_run still applies nothing until ticked.
        skip_errors=True,
    )
    for entry in summary.get("errors", []):
        entry["guidance"] = _guidance(str(entry.get("error", "")))
    return summary


def _decode_strict(raw: bytes, *, encoding: str = "utf-8") -> str:
    """Decode a form part exactly; invalid bytes are refused, never mangled."""
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValidationError(
            "that form contained bytes that are not valid UTF-8 text; "
            "nothing was saved -- retype the value or save the file as UTF-8 and try again"
        ) from exc


def _parse_multipart(body: bytes, content_type: str) -> dict[str, str]:
    """Read simple form fields and one uploaded text file from multipart."""
    boundary = ""
    for raw_part in content_type.split(";"):
        part = raw_part.strip()
        if part.startswith("boundary="):
            boundary = part.removeprefix("boundary=").strip('"')
    if not boundary:
        raise ValidationError("the upload did not arrive as a file form; try again")
    form: dict[str, str] = {}
    for chunk in body.split(b"--" + boundary.encode()):
        header, separator, payload = chunk.partition(b"\r\n\r\n")
        if not separator:
            continue
        disposition = _decode_strict(header)
        name = ""
        for raw_token in disposition.split(";"):
            token = raw_token.strip()
            if token.startswith("name="):
                name = token.removeprefix("name=").strip("\"'")
        if not name:
            continue
        raw = payload.removesuffix(b"\r\n")
        if name == "csv_file":
            # Strict: a legacy-encoded file is refused with guidance
            # instead of silently losing characters to replacement.
            value = decode_import_bytes(raw) if raw.strip() else ""
            if value.strip():
                form["csv_text"] = value
        else:
            form[name] = _decode_strict(raw, encoding="utf-8-sig")
    return form
