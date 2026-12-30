"""Shared constants, row lookups, and helpers for visitors.

The company registry (:mod:`frostline.visitors_companies`), the
visit workflow (:mod:`frostline.visitors`), and the reports
(:mod:`frostline.visitors_reports`) all name the same statuses,
select the same joined visit shape, and validate timestamps the
same way; those mechanics live here once.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import audit
from frostline.errors import NotFoundError, ValidationError
from frostline.sites_common import active_site_id
from frostline.timeutil import clean_ts, format_ts, now_ts, parse_ts
from frostline.validation import require_code

COMPANY_KINDS = ("contractor", "supplier", "other")
COMPANY_STATUSES = ("pending", "approved", "suspended")
VISIT_STATUSES = ("expected", "checked_in", "checked_out", "cancelled", "no_show")

# A visit with no planned departure is expected out within a long
# shift; the overstay report then has something honest to judge.
DEFAULT_VISIT_HOURS = 12

COMPANY_SELECT = "SELECT * FROM visitor_companies "
VISIT_SELECT = (
    "SELECT v.*, c.code AS company_code, c.name AS company_name, "
    "s.code AS site_code FROM visits v "
    "LEFT JOIN visitor_companies c ON c.id = v.company_id "
    "LEFT JOIN sites s ON s.id = v.site_id "
)


# The shared timestamp guard, under the name this domain uses.
_clean_ts = clean_ts

audit_visit = audit.entity_recorder("visit", "visitors.visit")
audit_company = audit.entity_recorder("visitor_company", "visitors.company")


def _company_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="company code")
    row: sqlite3.Row | None = conn.execute(
        COMPANY_SELECT + "WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("visitor company", normalized)
    return row


def _visit_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="visit number")
    row: sqlite3.Row | None = conn.execute(
        VISIT_SELECT + "WHERE v.number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("visit", normalized)
    return row


def _resolve_company_id(conn: sqlite3.Connection, company_code: str | None) -> int | None:
    if company_code is None:
        return None
    return int(_company_row(conn, company_code)["id"])


def _resolve_site_id(conn: sqlite3.Connection, site_code: str | None) -> int | None:
    return active_site_id(conn, site_code, refusal="visits cannot be booked there")


def _expected_window(expected_from: str | None, expected_until: str | None) -> tuple[str, str]:
    start = (
        _clean_ts(expected_from, field="expected from") if expected_from is not None else now_ts()
    )
    if expected_until is not None:
        until = _clean_ts(expected_until, field="expected until")
    else:
        try:
            until = format_ts(parse_ts(start) + timedelta(hours=DEFAULT_VISIT_HOURS))
        except OverflowError as exc:
            raise ValidationError(
                f"expected from {start} is too late for a default expected until"
            ) from exc
    if parse_ts(until) <= parse_ts(start):
        raise ValidationError(f"expected until {until} must be after expected from {start}")
    return start, until
