"""Planning: dock scheduling and the capacity forecast entry point.

Like :mod:`frostline.planning`, everything here is read-only: plans
are derived from current state and returned with their assumptions
stated, never applied. An operator decides; Frostline only makes the
decision informed and the arithmetic honest. The labour task queue
lives in :mod:`frostline.planning_tasks` and is re-exported below.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.planning import _as_of_date
from frostline.planning_capacity import capacity_forecast
from frostline.timeutil import format_date, parse_ts
from frostline.validation import require_positive_int

__all__ = ["TASK_TYPES", "capacity_forecast", "dock_schedule", "task_queue"]


def _parse_clock(text: str, *, field: str) -> time:
    try:
        hour_text, minute_text = text.strip().split(":", 1)
        return time(hour=int(hour_text), minute=int(minute_text))
    except (ValueError, AttributeError):
        raise ValidationError(f"{field} must be a time like 06:00, got {text!r}") from None


def _door_codes(doors: int | list[str]) -> list[str]:
    if isinstance(doors, int):
        require_positive_int(doors, field="doors")
        return [f"D{index}" for index in range(1, doors + 1)]
    codes = [door.strip().upper() for door in doors if door.strip()]
    if not codes:
        raise ValidationError("at least one dock door is required")
    if len(set(codes)) != len(codes):
        raise ValidationError("dock door codes must be unique")
    return codes


def dock_schedule(
    conn: sqlite3.Connection,
    *,
    doors: int | list[str],
    inbound_minutes: int,
    outbound_minutes: int,
    day_start: str,
    day_end: str,
    day: str | date | None = None,
) -> dict[str, Any]:
    """Assign a day's inbound and outbound appointments to dock doors.

    ``doors``, the inbound/outbound appointment durations, and the
    working day bounds are operator/site planning policy: the caller
    states all of them explicitly, because no door count, duration,
    or site hours are built in.

    Appointments come from receipts expected/arrived/receiving on the
    day and orders confirmed/picking/packed with a requested ship time
    that day. Assignment is greedy in requested-time order: each
    appointment takes its preferred door (a receipt's recorded door)
    when free, else the earliest-free door, starting late rather than
    overlapping. Anything that cannot finish by ``day_end`` is
    reported as a conflict with the reason, never silently dropped.
    Undated open receipts/orders are counted separately so the planner
    sees the unplanned remainder.
    """
    require_positive_int(inbound_minutes, field="inbound minutes")
    require_positive_int(outbound_minutes, field="outbound minutes")
    plan_day = _as_of_date(day)
    start_clock = _parse_clock(day_start, field="day start")
    end_clock = _parse_clock(day_end, field="day end")
    if end_clock <= start_clock:
        raise ValidationError("day end must be after day start")
    door_codes = _door_codes(doors)
    day_text = format_date(plan_day)

    appointments: list[dict[str, Any]] = []
    receipts = conn.execute(
        "SELECT receipts.reference, receipts.status, receipts.expected_at, "
        "receipts.arrived_at, receipts.dock_door, customers.code AS customer_code, "
        "COALESCE(SUM(receipt_lines.expected_qty), 0) AS expected_units "
        "FROM receipts JOIN customers ON customers.id = receipts.customer_id "
        "LEFT JOIN receipt_lines ON receipt_lines.receipt_id = receipts.id "
        "WHERE receipts.status IN ('expected', 'arrived', 'receiving') "
        "GROUP BY receipts.id"
    ).fetchall()
    unscheduled_receipts = 0
    for row in receipts:
        stamp = row["arrived_at"] or row["expected_at"]
        if not stamp or str(stamp)[:10] != day_text:
            unscheduled_receipts += 1
            continue
        appointments.append(
            {
                "kind": "inbound",
                "reference": row["reference"],
                "customer_code": row["customer_code"],
                "status": row["status"],
                "requested_at": stamp,
                "preferred_door": str(row["dock_door"]).upper() or None,
                "duration_minutes": inbound_minutes,
                "units": int(row["expected_units"]),
            }
        )
    orders = conn.execute(
        "SELECT orders.reference, orders.status, orders.requested_ship_at, "
        "orders.priority, customers.code AS customer_code, "
        "COALESCE(SUM(order_lines.qty_ordered), 0) AS ordered_units "
        "FROM orders JOIN customers ON customers.id = orders.customer_id "
        "LEFT JOIN order_lines ON order_lines.order_id = orders.id "
        "WHERE orders.status IN ('confirmed', 'picking', 'packed') "
        "GROUP BY orders.id"
    ).fetchall()
    unscheduled_orders = 0
    for row in orders:
        stamp = row["requested_ship_at"]
        if not stamp or str(stamp)[:10] != day_text:
            unscheduled_orders += 1
            continue
        appointments.append(
            {
                "kind": "outbound",
                "reference": row["reference"],
                "customer_code": row["customer_code"],
                "status": row["status"],
                "requested_at": stamp,
                "preferred_door": None,
                "duration_minutes": outbound_minutes,
                "units": int(row["ordered_units"]),
                "priority": int(row["priority"]),
            }
        )

    appointments.sort(
        key=lambda item: (
            item["requested_at"],
            0 if item["kind"] == "inbound" else 1,
            item["reference"],
        )
    )
    day_open = datetime.combine(plan_day, start_clock)
    day_close = datetime.combine(plan_day, end_clock)
    free_at = dict.fromkeys(door_codes, day_open)
    assignments: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for appointment in appointments:
        requested = parse_ts(str(appointment["requested_at"])).replace(tzinfo=None)
        earliest = max(requested, day_open)
        preferred = appointment["preferred_door"]
        if preferred in free_at and free_at[preferred] <= earliest:
            door = preferred
        else:
            door = min(door_codes, key=lambda code: (free_at[code], code))
        start = max(earliest, free_at[door])
        finish = start + timedelta(minutes=int(appointment["duration_minutes"]))
        if finish > day_close:
            conflicts.append(
                {
                    **appointment,
                    "reason": (
                        f"no door can finish by {day_end}; earliest finish {finish:%H:%M} on {door}"
                    ),
                }
            )
            continue
        free_at[door] = finish
        assignments.append(
            {
                **appointment,
                "door": door,
                "starts_at": f"{day_text}T{start:%H:%M}:00Z",
                "ends_at": f"{day_text}T{finish:%H:%M}:00Z",
                "delayed_minutes": int((start - earliest).total_seconds()) // 60,
            }
        )
    assignments.sort(key=lambda item: (item["starts_at"], item["door"]))
    return {
        "day": day_text,
        "doors": door_codes,
        "day_start": day_start,
        "day_end": day_end,
        "assignments": assignments,
        "conflicts": conflicts,
        "summary": {
            "appointments": len(appointments),
            "assigned": len(assignments),
            "conflicts": len(conflicts),
            "delayed": sum(1 for item in assignments if item["delayed_minutes"] > 0),
            "unscheduled_receipts": unscheduled_receipts,
            "unscheduled_orders": unscheduled_orders,
        },
    }


# The labour task queue lives in planning_tasks; re-exported so the
# public planning surface stays one module for callers.
from frostline.planning_tasks import TASK_TYPES, task_queue  # noqa: E402
