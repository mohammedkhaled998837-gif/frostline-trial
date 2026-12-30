"""Recall reports: summary, customer exposure, notification list.

Reports read the snapshot taken at open plus the recovery counters;
they never recompute scope from live stock, so a report run months
later says the same thing it said on the day, apart from recoveries
recorded since. Rates are exact basis points (10000 = 100%), rounded
half-up, and ``None`` when nothing shipped, because a recovery rate
over zero shipped units is undefined rather than perfect.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import ValidationError
from frostline.inventory_common import customer_row
from frostline.recall import (
    RECALL_STATUSES,
    _exposure_rows,
    _recall_row,
    exposure_dict,
    require_str,
)
from frostline.recall_schema import require_recall_schema
from frostline.timeutil import parse_date, today_utc
from frostline.validation import require_choice, where_clause


def _rate_bp(numerator: int, denominator: int) -> int | None:
    if denominator <= 0:
        return None
    return (numerator * 10000 * 2 + denominator) // (2 * denominator)


def recall_summary(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One recall's totals, containment state, and recovery rate."""
    require_recall_schema(conn)
    recall = _recall_row(conn, number)
    lots = conn.execute(
        "SELECT containment, COUNT(*) AS n, "
        "COALESCE(SUM(on_hand_units_at_open), 0) AS on_hand "
        "FROM recall_lots WHERE recall_id = ? GROUP BY containment",
        (recall["id"],),
    ).fetchall()
    by_containment = {str(row["containment"]): int(row["n"]) for row in lots}
    exposures = [exposure_dict(row) for row in _exposure_rows(conn, int(recall["id"]))]
    shipped = sum(int(item["shipped_units"]) for item in exposures)
    returned = sum(int(item["returned_units"]) for item in exposures)
    destroyed = sum(int(item["destroyed_units"]) for item in exposures)
    written_off = sum(int(item["written_off_units"]) for item in exposures)
    accounted = returned + destroyed + written_off
    return {
        "number": recall["number"],
        "customer_code": recall["customer_code"],
        "sku": recall["sku"],
        "status": recall["status"],
        "severity": recall["severity"],
        "reason": recall["reason"],
        "opened_at": recall["opened_at"],
        "contained_at": recall["contained_at"],
        "closed_at": recall["closed_at"],
        "affected_lot_count": sum(by_containment.values()),
        "lots_quarantined": by_containment.get("quarantined", 0),
        "lots_already_quarantined": by_containment.get("already_quarantined", 0),
        "lots_blocked": by_containment.get("blocked", 0),
        "lots_pending": by_containment.get("pending", 0),
        "on_hand_units_at_open": sum(int(row["on_hand"]) for row in lots),
        "shipped_units": shipped,
        "returned_units": returned,
        "destroyed_units": destroyed,
        "written_off_units": written_off,
        "accounted_units": accounted,
        "outstanding_units": shipped - accounted,
        "recovery_rate_bp": _rate_bp(accounted, shipped),
        "exposure_count": len(exposures),
        "customers_exposed": len({str(item["customer_code"]) for item in exposures}),
        "exposures_notified": sum(1 for item in exposures if item["notified_at"]),
    }


def customer_exposure(
    conn: sqlite3.Connection,
    *,
    number: str | None = None,
    customer_code: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Shipped/outstanding units grouped by customer across recalls."""
    require_recall_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if number is not None:
        clauses.append("e.recall_id = ?")
        params.append(_recall_row(conn, number)["id"])
    if customer_code is not None:
        clauses.append("e.customer_id = ?")
        params.append(customer_row(conn, require_str(customer_code, field="customer code"))["id"])
    if status is not None:
        clauses.append("r.status = ?")
        params.append(
            require_choice(require_str(status, field="status"), RECALL_STATUSES, field="status")
        )
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT c.code AS customer_code, c.name AS customer_name, "  # noqa: S608
        "COUNT(DISTINCT e.recall_id) AS recall_count, "
        "COUNT(*) AS exposure_count, "
        "SUM(e.shipped_units) AS shipped_units, "
        "SUM(e.returned_units) AS returned_units, "
        "SUM(e.destroyed_units) AS destroyed_units, "
        "SUM(e.written_off_units) AS written_off_units "
        "FROM recall_exposures e JOIN recalls r ON r.id = e.recall_id "
        "JOIN customers c ON c.id = e.customer_id "
        f"{where} GROUP BY c.code, c.name ORDER BY c.code",
        params,
    ).fetchall()
    customers = []
    for row in rows:
        shipped = int(row["shipped_units"])
        accounted = (
            int(row["returned_units"]) + int(row["destroyed_units"]) + int(row["written_off_units"])
        )
        customers.append(
            {
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "recall_count": int(row["recall_count"]),
                "exposure_count": int(row["exposure_count"]),
                "shipped_units": shipped,
                "returned_units": int(row["returned_units"]),
                "destroyed_units": int(row["destroyed_units"]),
                "written_off_units": int(row["written_off_units"]),
                "accounted_units": accounted,
                "outstanding_units": shipped - accounted,
                "recovery_rate_bp": _rate_bp(accounted, shipped),
            }
        )
    return {
        "customers": customers,
        "shipped_units": sum(int(item["shipped_units"]) for item in customers),
        "outstanding_units": sum(int(item["outstanding_units"]) for item in customers),
    }


def notification_list(
    conn: sqlite3.Connection, number: str, *, only_unnotified: bool = False
) -> dict[str, Any]:
    """Who must be told about a recall, with quantities and contacts."""
    require_recall_schema(conn)
    if not isinstance(only_unnotified, bool):
        raise ValidationError(f"only unnotified must be true or false, got {only_unnotified!r}")
    recall = _recall_row(conn, number)
    exposures = [exposure_dict(row) for row in _exposure_rows(conn, int(recall["id"]))]
    if only_unnotified:
        exposures = [item for item in exposures if not item["notified_at"]]
    grouped: dict[str, dict[str, Any]] = {}
    for item in exposures:
        entry = grouped.setdefault(
            str(item["customer_code"]),
            {
                "customer_code": item["customer_code"],
                "customer_email": item["customer_email"],
                "customer_phone": item["customer_phone"],
                "orders": [],
                "shipped_units": 0,
                "outstanding_units": 0,
                "notified_at": item["notified_at"],
            },
        )
        entry["orders"].append(
            {
                "order_reference": item["order_reference"],
                "lot_code": item["lot_code"],
                "shipped_units": item["shipped_units"],
                "outstanding_units": item["outstanding_units"],
            }
        )
        entry["shipped_units"] += int(item["shipped_units"])
        entry["outstanding_units"] += int(item["outstanding_units"])
        if item["notified_at"] and (
            not entry["notified_at"] or str(item["notified_at"]) < str(entry["notified_at"])
        ):
            entry["notified_at"] = item["notified_at"]
    customers = [grouped[code] for code in sorted(grouped)]
    return {
        "number": recall["number"],
        "status": recall["status"],
        "severity": recall["severity"],
        "customers": customers,
        "customer_count": len(customers),
        "shipped_units": sum(int(item["shipped_units"]) for item in customers),
        "outstanding_units": sum(int(item["outstanding_units"]) for item in customers),
    }


def open_recall_aging(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Open/contained recalls by age, oldest first, with outstanding."""
    require_recall_schema(conn)
    reference = (
        parse_date(require_str(as_of, field="as of"), field="as of") if as_of else today_utc()
    )
    rows = conn.execute(
        "SELECT number FROM recalls WHERE status IN ('open', 'contained') ORDER BY opened_at, id"
    ).fetchall()
    recalls = []
    for row in rows:
        summary = recall_summary(conn, str(row["number"]))
        opened = parse_date(str(summary["opened_at"])[:10], field="opened at")
        age_days = (reference - opened).days
        if age_days < 0:
            raise ValidationError(
                f"as-of date {reference.isoformat()} is before recall "
                f"{summary['number']} opened {opened.isoformat()}"
            )
        summary["age_days"] = age_days
        recalls.append(summary)
    return {
        "as_of": reference.isoformat(),
        "recalls": recalls,
        "open_count": len(recalls),
        "outstanding_units": sum(int(item["outstanding_units"]) for item in recalls),
    }
