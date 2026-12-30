"""Detail reports: customer stock statements and the audit trail.

Split out of :mod:`frostline.reports_periods` (which owns the period
reports: temperature compliance and throughput); the public names are
re-exported there, and in turn by :mod:`frostline.reports`, so
callers keep one entry point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.render import rows_to_dicts
from frostline.timeutil import format_ts, now_ts, parse_ts
from frostline.validation import require_code, require_non_negative_int, where_clause


def customer_statement(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Stock statement per customer: what is held, where, until when.

    This is the document a third-party cold store sends its clients.
    Only positive stock appears; a customer holding nothing still gets
    a statement with zero totals when asked for by code.
    """
    if customer_code is not None:
        code = require_code(customer_code, field="customer code")
        customers = conn.execute(
            "SELECT id, code, name FROM customers WHERE code = ?", (code,)
        ).fetchall()
        if not customers:
            raise NotFoundError("customer", code)
    else:
        customers = conn.execute(
            "SELECT id, code, name FROM customers WHERE status != 'closed' ORDER BY code"
        ).fetchall()

    statements: list[dict[str, Any]] = []
    for customer in customers:
        lines = rows_to_dicts(
            list(
                conn.execute(
                    "SELECT p.sku, p.name AS product_name, p.unit, p.temp_class, "
                    "lo.lot_code, lo.expiry_date, lo.status AS lot_status, "
                    "l.code AS location_code, ch.code AS chamber_code, "
                    "s.qty_units, s.reserved_units, "
                    "s.qty_units - s.reserved_units AS available_units "
                    "FROM stock s "
                    "JOIN lots lo ON lo.id = s.lot_id "
                    "JOIN products p ON p.id = lo.product_id "
                    "JOIN locations l ON l.id = s.location_id "
                    "JOIN chambers ch ON ch.id = l.chamber_id "
                    "WHERE p.customer_id = ? AND s.qty_units > 0 "
                    "ORDER BY p.sku, lo.expiry_date, lo.lot_code, l.code",
                    (int(customer["id"]),),
                )
            )
        )
        expiries = [str(line["expiry_date"]) for line in lines if line["expiry_date"]]
        statements.append(
            {
                "customer_code": str(customer["code"]),
                "customer_name": str(customer["name"]),
                "lines": lines,
                "total_units": sum(int(line["qty_units"]) for line in lines),
                "total_reserved": sum(int(line["reserved_units"]) for line in lines),
                "total_available": sum(int(line["available_units"]) for line in lines),
                "distinct_products": len({str(line["sku"]) for line in lines}),
                "distinct_lots": len({(str(line["sku"]), str(line["lot_code"])) for line in lines}),
                "earliest_expiry": min(expiries) if expiries else "",
            }
        )
    return {"generated_at": now_ts(), "statements": statements}


def audit_entries(
    conn: sqlite3.Connection,
    *,
    entity: str | None = None,
    entity_id: str | None = None,
    actor: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Filtered audit trail, newest first."""
    require_non_negative_int(limit, field="limit")
    require_non_negative_int(offset, field="offset")
    if limit == 0:
        raise ValidationError("limit must be greater than zero")
    clauses: list[str] = []
    params: list[object] = []
    if entity is not None:
        clauses.append("entity = ?")
        params.append(entity.strip().lower())
    if entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(str(entity_id))
    if actor is not None:
        clauses.append("actor = ?")
        params.append(actor.strip())
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(format_ts(parse_ts(since, field="since")))
    if until is not None:
        start_ts, end_ts = _window_bounds(since or "1970-01-01", until)
        del start_ts
        clauses.append("created_at < ?")
        params.append(end_ts)
    where = where_clause(clauses)
    params.extend([limit, offset])
    return rows_to_dicts(
        list(
            conn.execute(
                f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
                params,
            )
        )
    )


# _window_bounds from reports_periods, imported last: that module
# re-exports the detail reports from here, so importing it at the
# top would make this module fail to load when imported first.
# audit_entries only calls it at runtime.
from frostline.reports_periods import _window_bounds  # noqa: E402
