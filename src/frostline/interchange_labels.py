"""Printable text labels with Code 39 barcodes.

Warehouse labels have to survive a cold room and a cheap printer, so
Frostline renders them as plain text: a few human-readable lines plus
a Code 39 barcode drawn with block characters. Code 39 is the right
symbology here because it encodes the uppercase letters, digits, and
punctuation that operator codes already use, needs no licence, and
every handheld scanner reads it.

The encoding table below is the standard Code 39 table. Each
character is nine elements (bar, space, bar, ... bar), exactly three
of them wide; ``1`` marks a wide element. A mod-43 check character is
appended before the stop character so a mis-scan is detectable.
Frostline codes may contain characters Code 39 cannot represent
(underscore, slash is fine, lowercase is uppercased by validation);
label codes replace unsupported characters with ``-`` and the
human-readable lines always show the true code, so nothing is hidden.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.validation import require_code, require_positive_int

# Standard Code 39 element patterns: 9 elements per character, three
# wide (``1``) and six narrow (``0``), alternating bar/space from a bar.
CODE39_PATTERNS: dict[str, str] = {
    "0": "000110100",
    "1": "100100001",
    "2": "001100001",
    "3": "101100000",
    "4": "000110001",
    "5": "100110000",
    "6": "001110000",
    "7": "000100101",
    "8": "100100100",
    "9": "001100100",
    "A": "100001001",
    "B": "001001001",
    "C": "101001000",
    "D": "000011001",
    "E": "100011000",
    "F": "001011000",
    "G": "000001101",
    "H": "100001100",
    "I": "001001100",
    "J": "000011100",
    "K": "100000011",
    "L": "001000011",
    "M": "101000010",
    "N": "000010011",
    "O": "100010010",
    "P": "001010010",
    "Q": "000000111",
    "R": "100000110",
    "S": "001000110",
    "T": "000010110",
    "U": "110000001",
    "V": "011000001",
    "W": "111000000",
    "X": "010010001",
    "Y": "110010000",
    "Z": "011010000",
    "-": "010000101",
    ".": "110000100",
    " ": "011000100",
    "$": "010101000",
    "/": "010100010",
    "+": "010001010",
    "%": "000101010",
    "*": "010010100",
}

# Mod-43 checksum values follow this order.
CODE39_VALUES = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-. $/+%"

_WIDE_BAR = "██"
_NARROW_BAR = "█"
_WIDE_SPACE = "  "
_NARROW_SPACE = " "


def code39_checksum(text: str) -> str:
    """Return the mod-43 check character for ``text``."""
    total = 0
    for char in text:
        value = CODE39_VALUES.find(char)
        if value < 0:
            raise ValidationError(f"character {char!r} cannot be encoded in Code 39")
        total += value
    return CODE39_VALUES[total % 43]


def sanitize_label_code(text: str) -> str:
    """Map an operator code onto the Code 39 alphabet.

    Uppercase is preserved, unsupported characters become ``-``, and
    runs of separators collapse so the barcode stays scannable.
    """
    cleaned = "".join(char if char in CODE39_VALUES else "-" for char in text.upper())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("- ") or "-"


def code39_encode(text: str, *, checksum: bool = True) -> dict[str, Any]:
    """Encode ``text`` as a Code 39 barcode line of block characters.

    Returns the payload actually encoded (with check character), the
    human-readable form including start/stop asterisks, and the drawn
    barcode with quiet zones on both sides.
    """
    payload = text.upper()
    if not payload:
        raise ValidationError("barcode text must not be empty")
    unsupported = sorted({char for char in payload if char not in CODE39_VALUES})
    if unsupported:
        raise ValidationError(
            f"characters {''.join(unsupported)!r} cannot be encoded in Code 39; "
            "sanitize the code first"
        )
    check = code39_checksum(payload) if checksum else ""
    framed = f"*{payload}{check}*"
    pieces: list[str] = []
    for char in framed:
        pattern = CODE39_PATTERNS[char]
        for index, element in enumerate(pattern):
            is_bar = index % 2 == 0
            if is_bar:
                pieces.append(_WIDE_BAR if element == "1" else _NARROW_BAR)
            else:
                pieces.append(_WIDE_SPACE if element == "1" else _NARROW_SPACE)
        pieces.append(_NARROW_SPACE)  # inter-character gap
    barcode = "    " + "".join(pieces).rstrip() + "    "
    return {
        "payload": payload,
        "check_character": check,
        "human_readable": framed,
        "barcode": barcode,
    }


def _label_block(lines: list[str], barcode_code: str) -> dict[str, Any]:
    encoded = code39_encode(barcode_code)
    width = max([len(line) for line in lines] + [len(encoded["barcode"])])
    border = "+" + "-" * (width + 2) + "+"
    body = [f"| {line.ljust(width)} |" for line in lines]
    body.append(f"| {encoded['barcode'].ljust(width)} |")
    body.append(f"| {encoded['human_readable'].center(width)} |")
    return {
        "code": barcode_code,
        "check_character": encoded["check_character"],
        "text": "\n".join([border, *body, border]),
    }


def lot_label(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    sku: str,
    lot_code: str,
    location_code: str | None = None,
) -> dict[str, Any]:
    """A printable label for one lot, optionally at one location.

    Without a location the quantity is the lot total across locations;
    with one it is the quantity (and reservation) at that slot, which
    is what a putaway or pick label needs.
    """
    customer = require_code(customer_code, field="customer code")
    product_sku = require_code(sku, field="sku")
    lot = require_code(lot_code, field="lot code")
    row = conn.execute(
        "SELECT c.code AS customer_code, c.name AS customer_name, p.sku, "
        "p.name AS product_name, p.unit, p.temp_class, lo.id AS lot_id, "
        "lo.lot_code, lo.expiry_date, lo.status AS lot_status "
        "FROM lots lo JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "WHERE c.code = ? AND p.sku = ? AND lo.lot_code = ?",
        (customer, product_sku, lot),
    ).fetchone()
    if row is None:
        raise NotFoundError("lot", f"{customer}/{product_sku}/{lot}")
    location_label = "ALL LOCATIONS"
    if location_code:
        location = require_code(location_code, field="location code")
        stock = conn.execute(
            "SELECT s.qty_units, s.reserved_units FROM stock s "
            "JOIN locations l ON l.id = s.location_id "
            "WHERE s.lot_id = ? AND l.code = ?",
            (int(row["lot_id"]), location),
        ).fetchone()
        if stock is None:
            raise NotFoundError("stock", f"{lot} at {location}")
        qty = int(stock["qty_units"])
        reserved = int(stock["reserved_units"])
        location_label = location
    else:
        totals = conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) AS qty, "
            "COALESCE(SUM(reserved_units), 0) AS reserved FROM stock WHERE lot_id = ?",
            (int(row["lot_id"]),),
        ).fetchone()
        qty = int(totals["qty"])
        reserved = int(totals["reserved"])
    expiry = str(row["expiry_date"]) or "NO EXPIRY"
    lines = [
        f"{row['customer_code']}  {row['customer_name']}",
        f"{row['sku']}  {row['product_name']}",
        f"LOT {row['lot_code']}   EXP {expiry}   {str(row['temp_class']).upper()}",
        f"LOC {location_label}   QTY {qty} {row['unit']}   RESERVED {reserved}",
        f"STATUS {str(row['lot_status']).upper()}",
    ]
    barcode_code = sanitize_label_code(f"{customer}-{product_sku}-{lot}")
    label = _label_block(lines, barcode_code)
    label.update(
        {
            "kind": "lot",
            "customer_code": customer,
            "sku": product_sku,
            "lot_code": lot,
            "expiry_date": str(row["expiry_date"]),
            "location_code": location_label,
            "qty_units": qty,
            "reserved_units": reserved,
        }
    )
    return label


def location_label(conn: sqlite3.Connection, *, location_code: str) -> dict[str, Any]:
    """A printable label for one storage location slot."""
    code = require_code(location_code, field="location code")
    row = conn.execute(
        "SELECT l.code, l.aisle, l.rack, l.level, l.position, l.kind, "
        "l.capacity_units, l.status, ch.code AS chamber_code, ch.kind AS chamber_kind, "
        "COALESCE((SELECT SUM(s.qty_units) FROM stock s WHERE s.location_id = l.id), 0) "
        "AS held_units "
        "FROM locations l JOIN chambers ch ON ch.id = l.chamber_id WHERE l.code = ?",
        (code,),
    ).fetchone()
    if row is None:
        raise NotFoundError("location", code)
    address = " ".join(
        part
        for part in (
            f"AISLE {row['aisle']}" if row["aisle"] else "",
            f"RACK {row['rack']}" if row["rack"] else "",
            f"LEVEL {row['level']}" if row["level"] else "",
            f"POS {row['position']}" if row["position"] else "",
        )
        if part
    )
    capacity = int(row["capacity_units"])
    lines = [
        f"LOCATION {row['code']}",
        f"CHAMBER {row['chamber_code']} ({row['chamber_kind']})   {str(row['kind']).upper()}",
        address or "NO ADDRESS PARTS",
        f"HELD {row['held_units']}   CAPACITY {capacity or 'UNLIMITED'}",
        f"STATUS {str(row['status']).upper()}",
    ]
    label = _label_block(lines, sanitize_label_code(code))
    label.update(
        {
            "kind": "location",
            "location_code": code,
            "chamber_code": str(row["chamber_code"]),
            "held_units": int(row["held_units"]),
            "capacity_units": capacity,
        }
    )
    return label


def _sheet_text(labels: list[dict[str, Any]], *, columns: int, rows_per_page: int) -> str:
    """Lay label blocks side by side, paging with form feeds."""
    blocks = [str(label["text"]).split("\n") for label in labels]
    if not blocks:
        return ""
    pages: list[str] = []
    per_page = columns * rows_per_page
    for page_start in range(0, len(blocks), per_page):
        page_blocks = blocks[page_start : page_start + per_page]
        page_lines: list[str] = []
        for row_start in range(0, len(page_blocks), columns):
            row_blocks = page_blocks[row_start : row_start + columns]
            height = max(len(block) for block in row_blocks)
            widths = [max(len(line) for line in block) for block in row_blocks]
            for index in range(height):
                cells = []
                for block, width in zip(row_blocks, widths, strict=True):
                    cells.append((block[index] if index < len(block) else "").ljust(width))
                page_lines.append("  ".join(cells).rstrip())
            page_lines.append("")
        pages.append("\n".join(page_lines).rstrip())
    return "\n\f\n".join(pages) + "\n"


def label_sheet(
    conn: sqlite3.Connection,
    *,
    receipt_reference: str | None = None,
    location_prefix: str | None = None,
    chamber_code: str | None = None,
    columns: int = 2,
    rows_per_page: int = 4,
) -> dict[str, Any]:
    """A batch label sheet for a receipt or a run of locations.

    Exactly one source: a receipt (one lot label per received line, at
    its putaway location when known), a location code prefix, or a
    chamber (every location in it, in code order).
    """
    sources = [bool(receipt_reference), bool(location_prefix), bool(chamber_code)]
    if sum(sources) != 1:
        raise ValidationError(
            "choose exactly one label source: receipt_reference, location_prefix, or chamber_code"
        )
    columns = require_positive_int(columns, field="columns")
    rows_per_page = require_positive_int(rows_per_page, field="rows_per_page")
    labels: list[dict[str, Any]] = []
    source_description = ""
    if receipt_reference:
        reference = require_code(receipt_reference, field="receipt reference")
        receipt = conn.execute(
            "SELECT id FROM receipts WHERE reference = ?", (reference,)
        ).fetchone()
        if receipt is None:
            raise NotFoundError("receipt", reference)
        lines = conn.execute(
            "SELECT c.code AS customer_code, p.sku, rl.lot_code, l.code AS location_code "
            "FROM receipt_lines rl "
            "JOIN receipts r ON r.id = rl.receipt_id "
            "JOIN customers c ON c.id = r.customer_id "
            "JOIN products p ON p.id = rl.product_id "
            "LEFT JOIN locations l ON l.id = rl.location_id "
            "WHERE rl.receipt_id = ? ORDER BY rl.id",
            (int(receipt["id"]),),
        ).fetchall()
        labels = [
            lot_label(
                conn,
                customer_code=str(line["customer_code"]),
                sku=str(line["sku"]),
                lot_code=str(line["lot_code"]),
                location_code=str(line["location_code"]) if line["location_code"] else None,
            )
            for line in lines
        ]
        source_description = f"receipt {reference}"
    else:
        if location_prefix:
            prefix = require_code(location_prefix, field="location prefix")
            rows = conn.execute(
                "SELECT code FROM locations WHERE code LIKE ? ESCAPE '\\' ORDER BY code",
                (prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",),
            ).fetchall()
            source_description = f"locations starting {prefix}"
        else:
            chamber = require_code(chamber_code or "", field="chamber code")
            exists = conn.execute("SELECT id FROM chambers WHERE code = ?", (chamber,)).fetchone()
            if exists is None:
                raise NotFoundError("chamber", chamber)
            rows = conn.execute(
                "SELECT l.code FROM locations l JOIN chambers ch ON ch.id = l.chamber_id "
                "WHERE ch.code = ? ORDER BY l.code",
                (chamber,),
            ).fetchall()
            source_description = f"chamber {chamber}"
        labels = [location_label(conn, location_code=str(row["code"])) for row in rows]
    return {
        "source": source_description,
        "label_count": len(labels),
        "columns": columns,
        "rows_per_page": rows_per_page,
        "labels": labels,
        "text": _sheet_text(labels, columns=columns, rows_per_page=rows_per_page),
    }
