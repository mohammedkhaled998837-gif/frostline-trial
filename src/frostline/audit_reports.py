"""Audit retention and integrity reports.

Split from :mod:`frostline.audit_query` at the reporting seam:
query/export/summary live there, the age profile and structural
health of the trail live here. ``audit_query`` re-exports both
functions so existing callers keep one import path.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.timeutil import MAX_CLOCK_SKEW, format_ts, parse_ts, utcnow
from frostline.validation import require_int_range

# Age buckets for the retention report, in whole days before "now".
_AGE_BUCKETS: tuple[tuple[str, int | None], ...] = (
    ("days_0_30", 30),
    ("days_31_90", 90),
    ("days_91_180", 180),
    ("days_181_365", 365),
    ("days_over_365", None),
)


def _resolve_now(now: str | datetime | None) -> datetime:
    if now is None:
        return utcnow()
    if isinstance(now, str):
        return parse_ts(now, field="now")
    if now.tzinfo is None:
        raise ValidationError("now must be timezone-aware (for example a trailing Z)")
    return now


def retention_report(
    conn: sqlite3.Connection,
    *,
    retention_days: int = 365,
    now: str | datetime | None = None,
) -> dict[str, Any]:
    """Age profile against a retention horizon. Report only: no delete
    path exists here; ``beyond_horizon`` sizes an archival decision."""
    retention_days = require_int_range(
        retention_days, field="retention_days", minimum=1, maximum=36500
    )
    moment = _resolve_now(now)
    horizon = moment - timedelta(days=retention_days)
    horizon_ts = format_ts(horizon)
    stats = conn.execute(
        "SELECT COUNT(*) AS n, MIN(created_at) AS oldest, MAX(created_at) AS newest, "
        "MIN(id) AS first_id, MAX(id) AS last_id FROM audit_log"
    ).fetchone()
    beyond_row = conn.execute(
        "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM audit_log WHERE created_at < ?",
        (horizon_ts,),
    ).fetchone()
    buckets: dict[str, int] = {}
    # Younger bound of the current bucket; None = unbounded above, so
    # entries stamped at/after "now" still land in the youngest bucket.
    younger_days: int | None = None
    for name, upper_days in _AGE_BUCKETS:
        if upper_days is None:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM audit_log WHERE created_at < ?",
                (format_ts(moment - timedelta(days=younger_days or 0)),),
            ).fetchone()
        elif younger_days is None:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM audit_log WHERE created_at >= ?",
                (format_ts(moment - timedelta(days=upper_days)),),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM audit_log WHERE created_at >= ? AND created_at < ?",
                (
                    format_ts(moment - timedelta(days=upper_days)),
                    format_ts(moment - timedelta(days=younger_days)),
                ),
            ).fetchone()
        buckets[name] = int(row["n"])
        younger_days = upper_days
    return {
        "generated_at": format_ts(moment),
        "retention_days": retention_days,
        "horizon": horizon_ts,
        "total_entries": int(stats["n"]),
        "oldest_entry_at": stats["oldest"],
        "newest_entry_at": stats["newest"],
        "first_id": stats["first_id"],
        "last_id": stats["last_id"],
        "beyond_horizon": int(beyond_row["n"]),
        "oldest_beyond_horizon_at": beyond_row["oldest"],
        "age_buckets": buckets,
        "deletion": "not_performed",
    }


def integrity_check(
    conn: sqlite3.Connection,
    *,
    now: str | datetime | None = None,
    sample_limit: int = 20,
) -> dict[str, Any]:
    """Structural health of the trail: gaps, ordering, blank fields.

    The trail is append-only in application code, so any finding means
    something outside it touched the table (or a clock was badly
    wrong). Samples are capped; counts are complete.
    """
    sample_limit = require_int_range(sample_limit, field="sample_limit", minimum=1, maximum=200)
    moment = _resolve_now(now)
    future_limit = format_ts(moment + MAX_CLOCK_SKEW)
    rows = conn.execute(
        "SELECT id, actor, action, entity, created_at FROM audit_log ORDER BY id ASC"
    ).fetchall()
    missing_ranges: list[dict[str, int]] = []
    missing_count = 0
    out_of_order: list[int] = []
    blank: dict[str, list[int]] = {"actor": [], "action": [], "entity": []}
    malformed_time: list[int] = []
    future_time: list[int] = []
    previous_id: int | None = None
    latest_moment: datetime | None = None
    for row in rows:
        entry_id = int(row["id"])
        if previous_id is not None and entry_id > previous_id + 1:
            missing_count += entry_id - previous_id - 1
            if len(missing_ranges) < sample_limit:
                missing_ranges.append({"from_id": previous_id + 1, "to_id": entry_id - 1})
        previous_id = entry_id
        if not str(row["actor"]).strip():
            blank["actor"].append(entry_id)
        if not str(row["action"]).strip():
            blank["action"].append(entry_id)
        if not str(row["entity"]).strip():
            blank["entity"].append(entry_id)
        created = str(row["created_at"])
        try:
            moment_created = parse_ts(created, field="created_at")
        except ValidationError:
            malformed_time.append(entry_id)
            continue
        # Judge chronologically, not lexically: an offset timestamp
        # can sort after a later UTC instant as a string.
        if latest_moment is not None and moment_created < latest_moment:
            out_of_order.append(entry_id)
        else:
            latest_moment = moment_created
        if format_ts(moment_created) > future_limit:
            future_time.append(entry_id)
    problems = {
        "missing_ids": missing_count,
        "out_of_order_timestamps": len(out_of_order),
        "blank_actor": len(blank["actor"]),
        "blank_action": len(blank["action"]),
        "blank_entity": len(blank["entity"]),
        "malformed_timestamps": len(malformed_time),
        "future_timestamps": len(future_time),
    }
    return {
        "ok": all(count == 0 for count in problems.values()),
        "total_entries": len(rows),
        "first_id": int(rows[0]["id"]) if rows else None,
        "last_id": int(rows[-1]["id"]) if rows else None,
        "problems": problems,
        "samples": {
            "missing_id_ranges": missing_ranges,
            "out_of_order_ids": out_of_order[:sample_limit],
            "blank_actor_ids": blank["actor"][:sample_limit],
            "blank_action_ids": blank["action"][:sample_limit],
            "blank_entity_ids": blank["entity"][:sample_limit],
            "malformed_timestamp_ids": malformed_time[:sample_limit],
            "future_timestamp_ids": future_time[:sample_limit],
        },
    }
