"""Shared constants and validation for the budget modules.

Cost centres, budget lines, actuals, and reports all validate the
same handful of things -- a year, a month, a category code, an
amount cap -- and write audit entries the same way. Those live here
once so ``budgets``, ``budgets_centres``, ``budgets_actuals``, and
``budgets_reports`` cannot drift apart.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import NotFoundError
from frostline.validation import require_code, require_int_range

Connection = sqlite3.Connection
Record = dict[str, Any]

CENTRE_KINDS = (
    "operations",
    "warehouse",
    "transport",
    "maintenance",
    "admin",
    "sales",
    "other",
)
CENTRE_STATUSES = ("active", "closed")
BUDGET_STATUSES = ("draft", "approved", "locked")
MAX_AMOUNT_CENTS = 10**12
MAX_IMPORT_ROWS = 10_000

CENTRE_SELECT = (
    "SELECT c.*, s.code AS site_code FROM cost_centres c LEFT JOIN sites s ON s.id = c.site_id "
)


def clean_year(value: int) -> int:
    return require_int_range(value, field="budget year", minimum=2000, maximum=2100)


def clean_month(value: int) -> int:
    return require_int_range(value, field="month", minimum=1, maximum=12)


def clean_category(value: str) -> str:
    return require_code(value, field="budget category")


def budget_row(conn: Connection, year: int) -> sqlite3.Row:
    """Fetch the budget row for a year or raise."""
    clean = clean_year(year)
    row = fetch_one(conn, "SELECT * FROM budgets WHERE year = ?", (clean,))
    if row is None:
        raise NotFoundError("budget", str(clean))
    return row


def audit_budget(  # noqa: PLR0917 - mirrors audit.record's shape
    conn: Connection, actor: str | None, action: str, entity: str, entity_id: object, detail: Record
) -> None:
    audit.record(conn, actor, action, entity, entity_id, detail)
