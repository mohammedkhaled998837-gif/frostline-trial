"""Pallet aging: how long shipped pallets have been out.

Split from :mod:`frostline.pallets_reports`; ``pallets_reports``
re-exports :func:`aging_report` and ``AGING_BUCKETS`` so callers
have one import surface. Read-only and computed from the movement
ledger, like the rest of the pallet reports.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from datetime import date
from typing import Any

from frostline.catalog import require_customer
from frostline.errors import ValidationError
from frostline.pallets_common import CREDIT_KINDS
from frostline.pallets_schema import require_pallets_schema
from frostline.timeutil import parse_date, parse_ts, today_utc

AGING_BUCKETS = ("days_0_30", "days_31_60", "days_61_90", "days_90_plus")


def _bucket(age_days: int) -> str:
    if age_days <= 30:
        return "days_0_30"
    if age_days <= 60:
        return "days_31_60"
    if age_days <= 90:
        return "days_61_90"
    return "days_90_plus"


def _aging_for_pair(
    conn: sqlite3.Connection,
    *,
    customer: sqlite3.Row,
    pallet_type: sqlite3.Row,
    as_of: date,
) -> dict[str, Any] | None:
    """FIFO-match credits against shipments; age what is still out."""
    rows = conn.execute(
        "SELECT kind, qty, occurred_at FROM pallet_movements "
        "WHERE pallet_type_id = ? AND customer_id = ? "
        "ORDER BY occurred_at, id",
        (int(pallet_type["id"]), int(customer["id"])),
    ).fetchall()
    shipments: deque[list[Any]] = deque()  # [shipped_date, qty_remaining]
    credit_pool = 0
    for row in rows:
        occurred = parse_ts(str(row["occurred_at"])).date()
        if occurred > as_of:
            continue
        qty = int(row["qty"])
        if row["kind"] == "shipped_out":
            offset = min(credit_pool, qty)
            credit_pool -= offset
            if qty > offset:
                shipments.append([occurred, qty - offset])
        elif row["kind"] in CREDIT_KINDS:
            remaining = qty
            while remaining and shipments:
                take = min(remaining, int(shipments[0][1]))
                shipments[0][1] = int(shipments[0][1]) - take
                remaining -= take
                if shipments[0][1] == 0:
                    shipments.popleft()
            credit_pool += remaining
    outstanding = sum(int(item[1]) for item in shipments)
    if outstanding == 0 and credit_pool == 0:
        return None
    buckets = dict.fromkeys(AGING_BUCKETS, 0)
    lots = []
    for shipped_on, qty_remaining in shipments:
        age = (as_of - shipped_on).days
        buckets[_bucket(age)] += int(qty_remaining)
        lots.append(
            {
                "shipped_on": shipped_on.isoformat(),
                "qty_outstanding": int(qty_remaining),
                "age_days": age,
            }
        )
    deposit = int(pallet_type["deposit_cents"])
    return {
        "customer_code": str(customer["code"]),
        "pallet_type_code": str(pallet_type["code"]),
        "as_of": as_of.isoformat(),
        "outstanding": outstanding,
        "excess_credit": credit_pool,
        "oldest_shipped_on": lots[0]["shipped_on"] if lots else "",
        "oldest_age_days": lots[0]["age_days"] if lots else 0,
        **buckets,
        "deposit_cents": deposit,
        "liability_cents": (outstanding - credit_pool) * deposit,
        "lots": lots,
    }


def aging_report(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """How long shipped pallets have been out, oldest first per pair.

    Credits (returns, customer-supplied receipts, write-offs) are
    matched against the oldest shipments first, so the age shown is
    the age of the pallets still out, not an average that hides a
    forgotten load from last quarter. Movements after ``as_of`` are
    ignored, and a future ``as_of`` is refused: aging is a statement
    about today, not a projection.
    """
    require_pallets_schema(conn)
    as_of_date = parse_date(as_of, field="as of") if as_of else today_utc()
    if as_of_date > today_utc():
        raise ValidationError(f"as of {as_of_date} is in the future; aging is as of today")
    if customer_code is not None:
        customers = [require_customer(conn, customer_code)]
    else:
        customers = conn.execute(
            "SELECT DISTINCT c.* FROM customers c "
            "JOIN pallet_movements m ON m.customer_id = c.id ORDER BY c.code"
        ).fetchall()
    rows = []
    for customer in customers:
        types = conn.execute(
            "SELECT DISTINCT t.* FROM pallet_types t "
            "JOIN pallet_movements m ON m.pallet_type_id = t.id "
            "WHERE m.customer_id = ? AND t.exchangeable = 1 ORDER BY t.code",
            (int(customer["id"]),),
        ).fetchall()
        for pallet_type in types:
            row = _aging_for_pair(
                conn, customer=customer, pallet_type=pallet_type, as_of=as_of_date
            )
            if row is not None:
                rows.append(row)
    totals = dict.fromkeys(AGING_BUCKETS, 0)
    for row in rows:
        for bucket in AGING_BUCKETS:
            totals[bucket] += int(row[bucket])
    return {
        "as_of": as_of_date.isoformat(),
        "total_outstanding": sum(int(row["outstanding"]) for row in rows),
        **totals,
        "rows": rows,
    }
