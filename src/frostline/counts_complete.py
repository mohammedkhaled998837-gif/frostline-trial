"""Closing a cycle count: applying variances or cancelling.

Split from ``counts`` (opening, recording, and reading counts);
``counts`` re-exports both functions so existing callers are
unchanged. Completion is where a count stops being a snapshot and
starts moving stock, so its guards — reserved quantities, capacity,
temperature — live together here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.counts import (
    _LINE_SELECT,
    _fetch_count,
    _require_open,
    _summary,
    get_count,
)
from frostline.counts_common import (
    adjust_stock_qty,
    refresh_lot_status,
    resolve_lot,
    stock_row,
)
from frostline.errors import CapacityError, StateError
from frostline.inventory_common import (
    ensure_temperature_compatible,
    location_row,
    record_movement,
)
from frostline.timeutil import now_ts
from frostline.validation import optional_text

__all__ = ["cancel_count", "complete_count"]

_audit = audit.entity_recorder("count", "count")


def _revalidate_completion(
    conn: sqlite3.Connection,
    count: sqlite3.Row,
    planned: list[tuple[sqlite3.Row, int, int]],
    *,
    location_id: int,
    capacity: int,
) -> None:
    """Re-judge planned variances against fresh stock under the write lock.

    The planning checks ran before the transaction opened; a
    concurrent putaway or reservation may have landed since, so the
    reserved-quantity and capacity rules are judged again here.
    """
    for row, variance, _resulting in planned:
        current = stock_row(conn, lot_id=int(row["lot_id"]), location_id=location_id)
        current_qty = int(current["qty_units"]) if current is not None else 0
        reserved_now = int(current["reserved_units"]) if current is not None else 0
        if current_qty + variance < reserved_now or current_qty + variance < 0:
            raise StateError(
                f"count {count['id']} cannot be applied: lot {row['lot_code']} would "
                f"leave {current_qty + variance} units at {count['location_code']} "
                f"but {reserved_now} are reserved for orders"
            )
    if capacity > 0 and planned:
        stored_now = int(
            conn.execute(
                "SELECT COALESCE(SUM(qty_units), 0) FROM stock WHERE location_id = ?",
                (location_id,),
            ).fetchone()[0]
        )
        if stored_now + sum(variance for _row, variance, _r in planned) > capacity:
            raise CapacityError(
                f"count {count['id']} would overfill {count['location_code']}, "
                f"whose capacity is {capacity}; recount or move stock first"
            )


def complete_count(
    conn: sqlite3.Connection,
    count_id: int,
    *,
    allow_uncounted: bool = False,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Apply variances to stock and close the count.

    Every line must be counted unless ``allow_uncounted`` is set, in
    which case uncounted lines are taken as correct. A variance that
    would drive a stock row below its reserved quantity (or below
    zero) rejects the whole completion before anything is applied.
    """
    count = _fetch_count(conn, count_id)
    _require_open(count, "complete")
    lines = conn.execute(_LINE_SELECT, (count_id,)).fetchall()
    uncounted = [row for row in lines if row["counted_qty"] is None]
    if uncounted and not allow_uncounted:
        labels = ", ".join(
            f"{row['customer_code']}:{row['sku']}:{row['lot_code']}" for row in uncounted
        )
        raise StateError(
            f"count {count_id} has {len(uncounted)} uncounted line(s): {labels}; "
            "count them or complete with allow_uncounted"
        )
    location_id = int(count["location_id"])
    planned: list[tuple[sqlite3.Row, int, int]] = []
    for row in lines:
        if row["counted_qty"] is None:
            continue
        variance = int(row["counted_qty"]) - int(row["expected_qty"])
        if variance == 0:
            continue
        current = stock_row(conn, lot_id=int(row["lot_id"]), location_id=location_id)
        current_qty = int(current["qty_units"]) if current is not None else 0
        reserved = int(current["reserved_units"]) if current is not None else 0
        resulting = current_qty + variance
        if resulting < reserved or resulting < 0:
            raise StateError(
                f"count {count_id} cannot be applied: lot "
                f"{row['customer_code']}:{row['sku']}:{row['lot_code']} counted "
                f"{row['counted_qty']} against expected {row['expected_qty']}, which "
                f"would leave {resulting} units at {count['location_code']} but "
                f"{reserved} are reserved for orders; release the reservation or recount"
            )
        planned.append((row, variance, resulting))
    # Positive variances are stock arriving on paper: they must obey
    # the same capacity and temperature rules as a physical putaway,
    # or a count becomes a way to overfill a slot or park frozen
    # goods in an ambient chamber.
    location = location_row(conn, str(count["location_code"]))
    for row, variance, _resulting in planned:
        if variance > 0:
            ensure_temperature_compatible(conn, resolve_lot(conn, int(row["lot_id"])), location)
    capacity = int(location["capacity_units"])
    if capacity > 0 and planned:
        stored = int(
            conn.execute(
                "SELECT COALESCE(SUM(qty_units), 0) FROM stock WHERE location_id = ?",
                (location_id,),
            ).fetchone()[0]
        )
        resulting_total = stored + sum(variance for _row, variance, _r in planned)
        if resulting_total > capacity:
            raise CapacityError(
                f"count {count_id} would leave {resulting_total} units at "
                f"{count['location_code']}, whose capacity is {capacity}; "
                "recount or move stock before completing"
            )
    with db.transaction(conn):
        # Claim the count first: a concurrent completion of the same
        # count must not apply its variances a second time. The
        # planning checks above also re-judge against fresh stock
        # under the write lock, since a concurrent putaway or
        # reservation may have landed since they ran.
        claim = conn.execute(
            "UPDATE counts SET status = 'completed', completed_at = ? "
            "WHERE id = ? AND status = 'open'",
            (now_ts(), count_id),
        )
        if claim.rowcount != 1:
            raise StateError(f"count {count_id} is no longer open and cannot be completed")
        _revalidate_completion(conn, count, planned, location_id=location_id, capacity=capacity)
        for row, variance, _resulting in planned:
            adjust_stock_qty(
                conn, lot_id=int(row["lot_id"]), location_id=location_id, delta=variance
            )
            record_movement(
                conn,
                kind="count",
                lot_id=int(row["lot_id"]),
                qty_units=variance,
                from_location_id=location_id,
                to_location_id=location_id,
                reference=f"count:{count_id}",
                actor=actor,
                note=f"cycle count variance at {count['location_code']}",
            )
            refresh_lot_status(conn, int(row["lot_id"]))
        closing_note = optional_text(note, field="note") or str(count["note"])
        conn.execute(
            "UPDATE counts SET status = 'completed', completed_at = ?, note = ? WHERE id = ?",
            (now_ts(), closing_note, count_id),
        )
        _audit(
            conn,
            actor,
            "complete",
            count_id,
            {
                "location": count["location_code"],
                "adjusted_lines": len(planned),
                **_summary(lines),
            },
        )
    return get_count(conn, count_id)


def cancel_count(
    conn: sqlite3.Connection,
    count_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel an open count without applying anything to stock."""
    count = _fetch_count(conn, count_id)
    _require_open(count, "cancel")
    with db.transaction(conn):
        closing_note = optional_text(note, field="note") or str(count["note"])
        claim = conn.execute(
            "UPDATE counts SET status = 'cancelled', completed_at = ?, note = ? "
            "WHERE id = ? AND status = 'open'",
            (now_ts(), closing_note, count_id),
        )
        if claim.rowcount != 1:
            raise StateError(f"count {count_id} is no longer open and cannot be cancelled")
        _audit(conn, actor, "cancel", count_id, {"location": count["location_code"]})
    return get_count(conn, count_id)
