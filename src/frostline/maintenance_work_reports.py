"""Grouped maintenance reports: downtime by chamber, cost by asset.

Split from :mod:`frostline.maintenance_work`, which re-exports these
names. Both reports take an optional since/until window; downtime
counts closed minutes and open outages per chamber, cost sums
completed work-order cost and downtime per equipment item.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.maintenance_downtime import DOWNTIME_SELECT, downtime_dict
from frostline.maintenance_schema import require_maintenance_schema
from frostline.render import row_to_dict
from frostline.timeutil import normalize_ts

Connection = sqlite3.Connection
Record = dict[str, Any]


def _window(column: str, since: str | None, until: str | None) -> tuple[list[str], list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    for value, op, field in ((since, ">=", "since"), (until, "<=", "until")):
        if value is not None:
            clauses.append(f"{column} {op} ?")
            params.append(normalize_ts(value, field=field))
    return clauses, params


def downtime_by_chamber(
    conn: Connection, *, since: str | None = None, until: str | None = None
) -> list[Record]:
    """Closed downtime minutes and open outages grouped by chamber."""
    require_maintenance_schema(conn)
    clauses, params = _window("d.started_at", since, until)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(DOWNTIME_SELECT + where + "ORDER BY d.started_at", params).fetchall()
    grouped: dict[str, Record] = {}
    for row in rows:
        record = downtime_dict(row)
        key = str(record["chamber_code"] or "(none)")
        bucket = grouped.setdefault(
            key, {"chamber_code": key, "events": 0, "closed_minutes": 0, "open_events": 0}
        )
        bucket["events"] += 1
        if record["open"]:
            bucket["open_events"] += 1
        else:
            bucket["closed_minutes"] += int(record["minutes"])
    return sorted(grouped.values(), key=lambda item: -int(item["closed_minutes"]))


def cost_by_equipment(
    conn: Connection, *, since: str | None = None, until: str | None = None
) -> list[Record]:
    """Completed work-order cost and downtime grouped by asset."""
    require_maintenance_schema(conn)
    clauses, params = _window("w.completed_at", since, until)
    clauses.insert(0, "w.status = 'done'")
    sql = (
        "SELECT COALESCE(e.code, '(none)') AS equipment_code, COUNT(*) AS work_orders, "
        "SUM(w.cost_cents) AS cost_cents, SUM(w.downtime_minutes) AS downtime_minutes "
        "FROM maintenance_work_orders w LEFT JOIN maintenance_equipment e "
        "ON e.id = w.equipment_id WHERE "
        + " AND ".join(clauses)
        + " GROUP BY equipment_code ORDER BY cost_cents DESC"
    )
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]
