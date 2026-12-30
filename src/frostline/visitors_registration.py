"""Visitor pre-registration: putting a visit on the gate's list.

Split from :mod:`frostline.visitors` at the size seam;
``pre_register`` is re-exported there, so callers keep one
import. Names are spacing-collapsed so the already-on-site check
at check-in judges the same person the same way, and the insert
audits inside the caller's transaction.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ValidationError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_text
from frostline.visitors_common import (
    _expected_window,
    _resolve_company_id,
    _resolve_site_id,
    _visit_row,
    audit_visit,
)
from frostline.visitors_schema import require_visitors_schema


def _insert_visit(
    conn: sqlite3.Connection,
    *,
    visitor_name: str,
    company_id: int | None,
    site_id: int | None,
    host: str,
    purpose: str,
    expected_from: str,
    expected_until: str,
    escort_required: bool,
    vehicle_plate: str,
    actor: str | None,
) -> str:
    number = next_document_number(conn, prefix="VIS", table="visits")
    now = now_ts()
    conn.execute(
        "INSERT INTO visits (number, visitor_name, company_id, site_id, host, purpose, "
        "status, expected_from, expected_until, escort_required, vehicle_plate, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'expected', ?, ?, ?, ?, ?, ?)",
        (
            number,
            visitor_name,
            company_id,
            site_id,
            host,
            purpose,
            expected_from,
            expected_until,
            1 if escort_required else 0,
            vehicle_plate,
            now,
            now,
        ),
    )
    audit_visit(
        conn,
        actor,
        "pre_register",
        number,
        {"visitor_name": visitor_name, "host": host, "expected_from": expected_from},
    )
    return number


def pre_register(
    conn: sqlite3.Connection,
    *,
    visitor_name: str,
    host: str,
    purpose: str,
    company_code: str | None = None,
    site_code: str | None = None,
    expected_from: str | None = None,
    expected_until: str | None = None,
    escort_required: bool = False,
    vehicle_plate: str = "",
    actor: str | None = None,
) -> Record:
    """Pre-register a visitor so the gate is expecting them."""
    require_visitors_schema(conn)
    # Collapse internal spacing so "Sam  Reed" is the same person
    # as "Sam Reed" for the already-on-site check.
    clean_name = " ".join(require_text(visitor_name, field="visitor name").split())
    clean_host = require_text(host, field="host")
    clean_purpose = require_text(purpose, field="purpose")
    clean_plate = optional_text(vehicle_plate, field="vehicle plate", max_length=20)
    if not isinstance(escort_required, bool):
        raise ValidationError(f"escort required must be true or false, got {escort_required!r}")
    window_from, window_until = _expected_window(expected_from, expected_until)
    with db_module.transaction(conn):
        number = _insert_visit(
            conn,
            visitor_name=clean_name,
            company_id=_resolve_company_id(conn, company_code),
            site_id=_resolve_site_id(conn, site_code),
            host=clean_host,
            purpose=clean_purpose,
            expected_from=window_from,
            expected_until=window_until,
            escort_required=escort_required,
            vehicle_plate=clean_plate,
            actor=actor,
        )
        return row_to_dict(_visit_row(conn, number))
