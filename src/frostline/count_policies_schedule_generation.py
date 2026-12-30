"""Schedule generation: turning due locations into schedule items.

Split from :mod:`frostline.count_policies_schedule` (due judgement
and schedule items); ``count_policies_schedule`` re-exports
``generate_schedule`` so callers have one import surface.
Generation is idempotent: locations with an open count or an open
schedule item are skipped with the reason named, and open items
satisfied by a count completed since scheduling are closed first.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline import audit, db
from frostline.count_policies import (
    _close_satisfied_items,
    _policy_row,
    _require_active,
    resolve_policy,
)
from frostline.count_policies_classify import location_rows
from frostline.count_policies_terms import MAX_FREQUENCY_DAYS, _as_of
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import require_int_range

_audit_policy = audit.entity_recorder("count_policy", "count_schedule")


def _plus_days(day: date, days: int) -> date:
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max


def generate_schedule(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
    horizon_days: int = 0,
    actor: str | None = None,
) -> dict[str, Any]:
    """Schedule every due location under the active policy.

    Idempotent: locations with an open count or an open schedule
    item are skipped with the reason named, and open items satisfied
    by a count completed since scheduling are closed first.
    """
    policy = resolve_policy(conn, policy_code)
    _require_active(policy, "generate a schedule")
    horizon = require_int_range(
        horizon_days, field="horizon days", minimum=0, maximum=MAX_FREQUENCY_DAYS
    )
    day = _as_of(as_of)
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    with db.transaction(conn):
        fresh = _policy_row(conn, str(policy["code"]))
        _require_active(fresh, "generate a schedule")
        closed = _close_satisfied_items(conn, int(fresh["id"]))
        cutoff = _plus_days(day, horizon)
        for item in location_rows(conn, fresh, day):
            if (
                item["due_beyond_calendar"]
                or parse_date(str(item["due_date"]), field="due date") > cutoff
            ):
                continue
            if item["open_count_id"] is not None:
                skipped.append(
                    {
                        "location_code": item["location_code"],
                        "reason": "open_count",
                        "open_count_id": item["open_count_id"],
                    }
                )
                continue
            existing = conn.execute(
                "SELECT id FROM count_schedule_items WHERE policy_id = ? "
                "AND location_id = ? AND status IN ('scheduled', 'task_created')",
                (int(fresh["id"]), int(item["location_id"])),
            ).fetchone()
            if existing is not None:
                skipped.append(
                    {
                        "location_code": item["location_code"],
                        "reason": "already_scheduled",
                        "schedule_item_id": int(existing["id"]),
                    }
                )
                continue
            stamp = now_ts()
            cursor = conn.execute(
                "INSERT INTO count_schedule_items (policy_id, location_id, "
                "abc_class, velocity_units, last_counted_at, due_date, status, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
                (
                    int(fresh["id"]),
                    int(item["location_id"]),
                    item["abc_class"],
                    int(item["velocity_units"]),
                    item["last_counted_at"],
                    item["due_date"],
                    stamp,
                    stamp,
                ),
            )
            created.append(
                {
                    "schedule_item_id": int(cursor.lastrowid or 0),
                    "location_code": item["location_code"],
                    "chamber_code": item["chamber_code"],
                    "abc_class": item["abc_class"],
                    "velocity_units": int(item["velocity_units"]),
                    "due_date": item["due_date"],
                    "never_counted": item["never_counted"],
                    "days_overdue": item["days_overdue"],
                }
            )
        _audit_policy(
            conn,
            actor,
            "generate",
            int(fresh["id"]),
            {
                "code": fresh["code"],
                "as_of": format_date(day),
                "horizon_days": horizon,
                "created": len(created),
                "skipped": len(skipped),
                "closed": closed,
            },
        )
    return {
        "policy_code": policy["code"],
        "as_of": format_date(day),
        "horizon_days": horizon,
        "created": created,
        "skipped": skipped,
        "closed_items": closed,
        "summary": {
            "created": len(created),
            "skipped": len(skipped),
            "closed": closed,
        },
    }
