"""Outbound feeds: audit, stock changes, fixed-width shipments.

Three shapes cover most integrations a cold store is asked for:

- The **audit feed** is JSON Lines, one event per line, filtered by
  time, entity, or actor, so a downstream system can tail what
  changed without scraping the database.
- **Stock changes since** aggregates the movement ledger per lot and
  location from a timestamp, which is how a customer's ERP reconciles
  what the warehouse says it holds. Deltas follow the ledger
  convention: a positive row counts at its destination location, a
  negative row at its source; ``ship`` rows carry no location (the
  units left at pick time) and are reported separately as shipped
  units rather than distorting a location balance.
- The **fixed-width shipment file (Frostline layout)** is Frostline's
  own 104-character HD/SH/TR record layout. It is not EDIFACT, X12,
  or any other standard EDI format; the separate ``edi`` commands
  handle EDI 940/945. The record layout is documented on
  :func:`export_shipments_fixed_width` and the parser validates it
  strictly, including header/trailer control totals, so a truncated
  file fails loudly instead of importing half a shipment.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from frostline.audit import entry_dict
from frostline.errors import ValidationError
from frostline.timeutil import normalize_ts, now_ts, parse_date
from frostline.validation import optional_text, require_positive_int, where_clause

# ---------------------------------------------------------------------------
# Audit feed (JSON Lines)
# ---------------------------------------------------------------------------


def audit_feed(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    entity: str | None = None,
    actor: str | None = None,
    limit: int = 10000,
) -> list[dict[str, Any]]:
    """Audit events in chronological order, ready to serialize.

    ``detail`` is decoded back into an object when it was stored as
    JSON, so consumers do not parse JSON inside JSON.
    """
    limit = require_positive_int(limit, field="limit")
    clauses: list[str] = []
    params: list[object] = []
    if since:
        clauses.append("created_at >= ?")
        params.append(normalize_ts(since, field="since"))
    if until:
        clauses.append("created_at <= ?")
        params.append(normalize_ts(until, field="until"))
    if entity:
        clauses.append("entity = ?")
        params.append(optional_text(entity, field="entity", max_length=80))
    if actor:
        clauses.append("actor = ?")
        params.append(optional_text(actor, field="actor", max_length=80))
    where = where_clause(clauses)
    params.append(limit)
    # The feed forwards detail as stored: no redaction, and a list
    # payload stays the stored string rather than decoding.
    return [
        entry_dict(row, redact=False, decode_list_detail=False)
        for row in conn.execute(
            f"SELECT id, actor, action, entity, entity_id, detail, created_at "  # noqa: S608
            f"FROM audit_log {where} ORDER BY id LIMIT ?",
            params,
        )
    ]


def audit_feed_jsonl(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    entity: str | None = None,
    actor: str | None = None,
    limit: int = 10000,
) -> str:
    """The audit feed as JSON Lines text (one event per line)."""
    events = audit_feed(conn, since=since, until=until, entity=entity, actor=actor, limit=limit)
    return "".join(json.dumps(event, sort_keys=True) + "\n" for event in events)


# ---------------------------------------------------------------------------
# Stock changes since a timestamp
# ---------------------------------------------------------------------------


def stock_changes(conn: sqlite3.Connection, *, since: str) -> dict[str, Any]:
    """Net stock movement per lot/location since ``since`` (inclusive).

    Each row carries the net delta, the movement count, a per-kind
    breakdown, and the current quantity at that slot, so a consumer
    can both apply the delta and verify the result.
    """
    start = normalize_ts(since, field="since")
    rows = conn.execute(
        "SELECT m.kind, m.qty_units, m.from_location_id, m.to_location_id, "
        "c.code AS customer_code, p.sku, lo.lot_code, lo.id AS lot_id "
        "FROM movements m "
        "JOIN lots lo ON lo.id = m.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "WHERE m.created_at >= ? ORDER BY m.id",
        (start,),
    ).fetchall()
    location_codes = {
        int(row["id"]): str(row["code"]) for row in conn.execute("SELECT id, code FROM locations")
    }
    aggregated: dict[tuple[int, int], dict[str, Any]] = {}
    shipped_units = 0
    for row in rows:
        qty = int(row["qty_units"])
        kind = str(row["kind"])
        location_id = row["to_location_id"] if qty > 0 else row["from_location_id"]
        if location_id is None:
            if kind == "ship":
                shipped_units += abs(qty)
            continue
        key = (int(row["lot_id"]), int(location_id))
        entry = aggregated.setdefault(
            key,
            {
                "customer_code": str(row["customer_code"]),
                "sku": str(row["sku"]),
                "lot_code": str(row["lot_code"]),
                "location_code": location_codes.get(int(location_id), ""),
                "net_delta": 0,
                "movements": 0,
                "by_kind": {},
            },
        )
        entry["net_delta"] += qty
        entry["movements"] += 1
        entry["by_kind"][kind] = entry["by_kind"].get(kind, 0) + qty
    changes = []
    for (lot_id, location_id), entry in aggregated.items():
        current = conn.execute(
            "SELECT qty_units, reserved_units FROM stock WHERE lot_id = ? AND location_id = ?",
            (lot_id, location_id),
        ).fetchone()
        entry["current_qty_units"] = int(current["qty_units"]) if current else 0
        entry["current_reserved_units"] = int(current["reserved_units"]) if current else 0
        changes.append(entry)
    changes.sort(key=lambda e: (e["customer_code"], e["sku"], e["lot_code"], e["location_code"]))
    return {
        "since": start,
        "generated_at": now_ts(),
        "shipped_units": shipped_units,
        "change_count": len(changes),
        "changes": changes,
    }


# ---------------------------------------------------------------------------
# Fixed-width shipment file (Frostline layout, not standard EDI)
# ---------------------------------------------------------------------------
#
# Record layout, every record exactly 104 characters plus newline:
#
# Header  "HD" + generated date YYYYMMDD (8) + period start YYYYMMDD (8)
#         + period end YYYYMMDD (8) + spaces to 104.
# Detail  "SH" + order reference (20, left) + customer code (15, left)
#         + SKU (20, left) + lot code (20, left)
#         + quantity (10, right, zero padded)
#         + ship date YYYYMMDD (8) + expiry date YYYYMMDD or spaces (8)
#         + tracking (1..? see widths below) -- tracking is not carried;
#         the final field is reserved spaces for partner extensions.
# Trailer "TR" + detail record count (10, zero padded)
#         + total quantity (12, zero padded) + spaces to 104.
#
# Codes longer than their field are an export error, never silently
# truncated: a truncated lot code at the partner is worse than no file.

SHIPMENT_RECORD_LENGTH = 104
# Compatibility alias for the former name; new code should use
# SHIPMENT_RECORD_LENGTH. The stored record layout is unchanged.
EDI_RECORD_LENGTH = SHIPMENT_RECORD_LENGTH
_SHIPMENT_FIELDS = (
    ("order_reference", 20),
    ("customer_code", 15),
    ("sku", 20),
    ("lot_code", 20),
)


def _shipment_text(value: str, width: int, *, field: str) -> str:
    if len(value) > width:
        raise ValidationError(
            f"{field} {value!r} is {len(value)} characters; "
            f"the fixed-width shipment field holds {width}"
        )
    if not value.isascii():
        raise ValidationError(
            f"{field} {value!r} is not ASCII; fixed-width shipment fields are ASCII only"
        )
    return value.ljust(width)


def _shipment_date(value: str, *, field: str) -> str:
    if not value:
        return " " * 8
    return parse_date(value[:10], field=field).strftime("%Y%m%d")


def export_shipments_fixed_width(
    conn: sqlite3.Connection, *, period_start: str, period_end: str
) -> str:
    """Fixed-width shipment file (Frostline layout) for a date period.

    One detail record per order/customer/SKU/lot combination, summed
    across allocations. This is Frostline's own layout, not EDIFACT,
    X12, or any other standard EDI format. See the layout comment
    above this section.
    """
    start = parse_date(period_start, field="period_start")
    end = parse_date(period_end, field="period_end")
    if end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    rows = conn.execute(
        "SELECT o.reference AS order_reference, c.code AS customer_code, p.sku, "
        "lo.lot_code, lo.expiry_date, substr(o.shipped_at, 1, 10) AS ship_date, "
        "SUM(a.qty_units) AS qty_units "
        "FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN orders o ON o.id = ol.order_id "
        "JOIN customers c ON c.id = o.customer_id "
        "JOIN products p ON p.id = ol.product_id "
        "JOIN lots lo ON lo.id = a.lot_id "
        "WHERE a.status = 'shipped' AND o.shipped_at != '' "
        "AND substr(o.shipped_at, 1, 10) BETWEEN ? AND ? "
        "GROUP BY o.reference, c.code, p.sku, lo.lot_code, lo.expiry_date, ship_date "
        "ORDER BY ship_date, o.reference, p.sku, lo.lot_code",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    header = (
        "HD" + now_ts()[:10].replace("-", "") + start.strftime("%Y%m%d") + end.strftime("%Y%m%d")
    ).ljust(SHIPMENT_RECORD_LENGTH)
    lines = [header]
    total_qty = 0
    for row in rows:
        qty = int(row["qty_units"])
        total_qty += qty
        detail = "SH"
        for field, width in _SHIPMENT_FIELDS:
            detail += _shipment_text(str(row[field]), width, field=field)
        detail += f"{qty:010d}"
        detail += _shipment_date(str(row["ship_date"]), field="ship_date")
        detail += _shipment_date(str(row["expiry_date"]), field="expiry_date")
        lines.append(detail.ljust(SHIPMENT_RECORD_LENGTH))
    trailer = f"TR{len(rows):010d}{total_qty:012d}".ljust(SHIPMENT_RECORD_LENGTH)
    lines.append(trailer)
    return "\n".join(lines) + "\n"


# Compatibility alias for the former name; the file layout is unchanged.
export_shipments_edi = export_shipments_fixed_width


def _parse_shipment_date(raw: str, *, field: str, line_number: int) -> str:
    if raw.strip() == "":
        return ""
    if len(raw) != 8 or not raw.isdigit():
        raise ValidationError(f"line {line_number}: {field} must be YYYYMMDD, got {raw!r}")
    parsed = parse_date(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}", field=field)
    return parsed.isoformat()


def parse_shipments_fixed_width(text: str) -> dict[str, Any]:
    """Parse and validate a fixed-width shipment file (Frostline layout).

    This layout is not EDIFACT, X12, or any other standard EDI
    format. Strict on purpose: record lengths, record types, numeric
    fields, and the trailer control totals must all agree, or the
    whole file is rejected with the offending line number.
    """
    raw_lines = [line for line in text.split("\n") if line != ""]
    if len(raw_lines) < 2:
        raise ValidationError(
            "fixed-width shipment file needs at least a header and a trailer record"
        )
    for number, line in enumerate(raw_lines, start=1):
        if len(line) != SHIPMENT_RECORD_LENGTH:
            raise ValidationError(
                f"line {number}: record is {len(line)} characters, "
                f"expected {SHIPMENT_RECORD_LENGTH}"
            )
    header = raw_lines[0]
    if not header.startswith("HD"):
        raise ValidationError("line 1: header record must start with HD")
    generated = _parse_shipment_date(header[2:10], field="generated date", line_number=1)
    period_start = _parse_shipment_date(header[10:18], field="period start", line_number=1)
    period_end = _parse_shipment_date(header[18:26], field="period end", line_number=1)
    trailer = raw_lines[-1]
    if not trailer.startswith("TR"):
        raise ValidationError(f"line {len(raw_lines)}: trailer record must start with TR")
    count_raw, total_raw = trailer[2:12], trailer[12:24]
    if not count_raw.isdigit() or not total_raw.isdigit():
        raise ValidationError("trailer control totals must be zero-padded numbers")
    shipments: list[dict[str, Any]] = []
    total_qty = 0
    for number, line in enumerate(raw_lines[1:-1], start=2):
        if not line.startswith("SH"):
            raise ValidationError(f"line {number}: detail record must start with SH")
        qty_raw = line[77:87]
        if not qty_raw.isdigit():
            raise ValidationError(f"line {number}: quantity must be zero-padded digits")
        qty = int(qty_raw)
        total_qty += qty
        shipments.append(
            {
                "order_reference": line[2:22].strip(),
                "customer_code": line[22:37].strip(),
                "sku": line[37:57].strip(),
                "lot_code": line[57:77].strip(),
                "qty_units": qty,
                "ship_date": _parse_shipment_date(
                    line[87:95], field="ship date", line_number=number
                ),
                "expiry_date": _parse_shipment_date(
                    line[95:103], field="expiry date", line_number=number
                ),
            }
        )
    if int(count_raw) != len(shipments):
        raise ValidationError(
            f"trailer says {count_raw} detail records but the file holds {len(shipments)}"
        )
    if int(total_raw) != total_qty:
        raise ValidationError(
            f"trailer total quantity {total_raw} does not match detail sum {total_qty}"
        )
    return {
        "format": "fixed-width shipment file (Frostline layout)",
        "generated_date": generated,
        "period_start": period_start,
        "period_end": period_end,
        "record_count": len(shipments),
        "total_qty_units": total_qty,
        "shipments": shipments,
    }


# Compatibility alias for the former name; the file layout is unchanged.
parse_shipments_edi = parse_shipments_fixed_width
