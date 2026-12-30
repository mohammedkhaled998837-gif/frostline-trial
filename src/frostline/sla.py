"""Customer service levels: dispatch lead time, OTIF, excursion tolerance.

One row per customer in ``customer_service_levels``. These targets are
whatever the operator agreed with the customer, so there are no
defaults: a customer without a configured row has no targets at all
(``None``, flagged ``configured: false``) and is not judged against
invented ones. The first :func:`set_service_level` for a customer must
therefore state all three targets explicitly; later calls may update
one target at a time and keep the stored values for the rest.

Targets are exact integers: OTIF in basis points (9500 = 95.00%),
lead time in whole hours, excursion tolerance in whole minutes.
Evaluation and breach reporting live in :mod:`frostline.sla_reports`.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.catalog import require_customer
from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.sla_schema import require_sla_schema
from frostline.timeutil import format_date, format_ts, now_ts, parse_date
from frostline.validation import capped_limit, optional_text, require_int_range

UTC = timezone.utc

Connection = sqlite3.Connection
Record = dict[str, Any]

MAX_LEAD_HOURS = 8760
MAX_TOLERANCE_MINUTES = 525600
MAX_PERIOD_DAYS = 3662

_audit = audit.entity_recorder("customer", "sla")

_PERCENT_RE = re.compile(r"^(\d{1,3})(?:\.(\d{1,2}))?$")


def parse_percent_bp(text: str, *, field: str = "percent") -> int:
    """Parse a percent like ``95`` or ``95.5`` into exact basis points."""
    match = _PERCENT_RE.match(text.strip())
    if match is None:
        raise ValidationError(
            f"{field} must be a percent between 0 and 100 with at most two decimals, got {text!r}"
        )
    whole = int(match.group(1))
    fraction = (match.group(2) or "").ljust(2, "0")
    bp = whole * 100 + (int(fraction) if fraction else 0)
    if bp > 10000:
        raise ValidationError(f"{field} must not exceed 100, got {text!r}")
    return bp


def format_percent_bp(bp: int) -> str:
    """Render basis points as a percent string, e.g. 9550 -> '95.50%'."""
    return f"{bp // 100}.{bp % 100:02d}%"


def period_bounds(start: str, end: str) -> tuple[date, date, str, str]:
    """Validate an inclusive date period; return dates and UTC bounds.

    The returned timestamps are ``[start 00:00Z, end+1day 00:00Z)`` so
    period membership is a simple half-open comparison on ISO text.
    """
    first = parse_date(start, field="period start")
    last = parse_date(end, field="period end")
    if last < first:
        raise ValidationError(f"period end {end} is before period start {start}")
    if (last - first).days + 1 > MAX_PERIOD_DAYS:
        raise ValidationError(f"period spans more than {MAX_PERIOD_DAYS} days; narrow the range")
    start_ts = format_ts(datetime.combine(first, time.min, tzinfo=UTC))
    end_ts = format_ts(datetime.combine(last + timedelta(days=1), time.min, tzinfo=UTC))
    return first, last, start_ts, end_ts


def _enrich(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["otif_target"] = format_percent_bp(int(record["otif_target_bp"]))
    record["configured"] = True
    return record


def _unconfigured(customer: sqlite3.Row) -> Record:
    """No row, no targets: every target reads ``None``, never a default."""
    return {
        "id": None,
        "customer_id": int(customer["id"]),
        "customer_code": str(customer["code"]),
        "dispatch_lead_hours": None,
        "otif_target_bp": None,
        "otif_target": None,
        "excursion_tolerance_minutes": None,
        "effective_from": "",
        "note": "",
        "configured": False,
    }


_SELECT = (
    "SELECT s.*, c.code AS customer_code FROM customer_service_levels s "
    "JOIN customers c ON c.id = s.customer_id "
)


def get_service_level(conn: Connection, customer_code: str) -> Record:
    """Return the customer's service level, or no targets if unconfigured."""
    require_sla_schema(conn)
    customer = require_customer(conn, customer_code)
    row = conn.execute(_SELECT + "WHERE s.customer_id = ?", (int(customer["id"]),)).fetchone()
    if row is None:
        return _unconfigured(customer)
    return _enrich(row)


def list_service_levels(conn: Connection, *, limit: int = 200) -> list[Record]:
    """Configured service levels only, ordered by customer code."""
    require_sla_schema(conn)
    checked = capped_limit(limit)
    rows = conn.execute(_SELECT + "ORDER BY c.code LIMIT ?", (checked,)).fetchall()
    return [_enrich(row) for row in rows]


def set_service_level(
    conn: Connection,
    customer_code: str,
    *,
    dispatch_lead_hours: int | None = None,
    otif_target_bp: int | None = None,
    excursion_tolerance_minutes: int | None = None,
    effective_from: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Create or update a customer's service level.

    The first set for a customer must state all three targets
    explicitly — there are no defaults to fall back on. Once a row
    exists, unspecified fields keep their stored values, so a partial
    update changes only what it names. The customer lookup and the
    write share one transaction so a customer closed concurrently
    cannot gain a fresh contract unnoticed.
    """
    require_sla_schema(conn)
    if dispatch_lead_hours is not None:
        require_int_range(
            dispatch_lead_hours,
            field="dispatch lead hours",
            minimum=1,
            maximum=MAX_LEAD_HOURS,
        )
    if otif_target_bp is not None:
        require_int_range(otif_target_bp, field="OTIF target", minimum=0, maximum=10000)
    if excursion_tolerance_minutes is not None:
        require_int_range(
            excursion_tolerance_minutes,
            field="excursion tolerance minutes",
            minimum=0,
            maximum=MAX_TOLERANCE_MINUTES,
        )
    effective = ""
    if effective_from:
        effective = format_date(parse_date(effective_from, field="effective from"))
    clean_note = optional_text(note, field="note") if note is not None else None
    with db_module.transaction(conn):
        customer = require_customer(conn, customer_code)
        if str(customer["status"]) == "closed":
            raise ValidationError(
                f"customer {customer['code']} is closed; service levels "
                "cannot be set for a closed customer"
            )
        current = get_service_level(conn, str(customer["code"]))
        if not current["configured"]:
            missing = [
                name
                for name, value in (
                    ("dispatch_lead_hours (--lead-hours)", dispatch_lead_hours),
                    ("otif_target_bp (--otif-target)", otif_target_bp),
                    (
                        "excursion_tolerance_minutes (--excursion-tolerance-minutes)",
                        excursion_tolerance_minutes,
                    ),
                )
                if value is None
            ]
            if missing:
                raise ValidationError(
                    f"customer {customer['code']} has no service level yet, so all "
                    "three targets must be stated explicitly; missing: " + ", ".join(missing)
                )
        values = {
            "dispatch_lead_hours": (
                dispatch_lead_hours
                if dispatch_lead_hours is not None
                else int(current["dispatch_lead_hours"])
            ),
            "otif_target_bp": (
                otif_target_bp if otif_target_bp is not None else int(current["otif_target_bp"])
            ),
            "excursion_tolerance_minutes": (
                excursion_tolerance_minutes
                if excursion_tolerance_minutes is not None
                else int(current["excursion_tolerance_minutes"])
            ),
            "effective_from": effective
            if effective_from is not None
            else str(current["effective_from"]),
            "note": clean_note if clean_note is not None else str(current["note"]),
        }
        stamp = now_ts()
        conn.execute(
            "INSERT INTO customer_service_levels (customer_id, "
            "dispatch_lead_hours, otif_target_bp, excursion_tolerance_minutes, "
            "effective_from, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(customer_id) DO UPDATE SET "
            "dispatch_lead_hours = excluded.dispatch_lead_hours, "
            "otif_target_bp = excluded.otif_target_bp, "
            "excursion_tolerance_minutes = excluded.excursion_tolerance_minutes, "
            "effective_from = excluded.effective_from, note = excluded.note, "
            "updated_at = excluded.updated_at",
            (
                int(customer["id"]),
                values["dispatch_lead_hours"],
                values["otif_target_bp"],
                values["excursion_tolerance_minutes"],
                values["effective_from"],
                values["note"],
                stamp,
                stamp,
            ),
        )
        _audit(conn, actor, "set", str(customer["code"]), values)
        return get_service_level(conn, str(customer["code"]))


def clear_service_level(
    conn: Connection, customer_code: str, *, actor: str | None = None
) -> Record:
    """Remove a configured service level, leaving the customer with no targets."""
    require_sla_schema(conn)
    with db_module.transaction(conn):
        customer = require_customer(conn, customer_code)
        cursor = conn.execute(
            "DELETE FROM customer_service_levels WHERE customer_id = ?",
            (int(customer["id"]),),
        )
        if cursor.rowcount:
            _audit(conn, actor, "clear", str(customer["code"]))
        return get_service_level(conn, str(customer["code"]))
