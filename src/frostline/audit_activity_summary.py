"""Activity summary over the append-only audit trail.

Split out of :mod:`frostline.audit_query` (filtered queries and
exports), which re-exports :func:`summary` so callers may import
it from either module. Nothing here updates or deletes a row.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.audit_filters import _grouped_counts, _window_clauses
from frostline.validation import require_int_range, where_clause


def summary(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    top: int = 10,
) -> dict[str, Any]:
    """Activity summary over an optional window.

    Counts by action/day are complete, actors are the busiest ``top``,
    and the taxonomy lists every action with the entities it touched.
    Ties break alphabetically so two runs over the same data agree.
    """
    top = require_int_range(top, field="top", minimum=1, maximum=100)
    clauses, params = _window_clauses(since, until)
    where = where_clause(clauses)
    total_row = conn.execute(
        f"SELECT COUNT(*) AS n FROM audit_log {where}",  # noqa: S608
        params,
    ).fetchone()
    by_action = _grouped_counts(conn, where, params, "action")
    by_actor = _grouped_counts(conn, where, params, "actor", limit=top)
    by_day = _grouped_counts(conn, where, params, "day", busiest_first=False)
    taxonomy: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        f"SELECT action, entity, COUNT(*) AS n FROM audit_log {where} "  # noqa: S608
        "GROUP BY action, entity ORDER BY action ASC, entity ASC",
        params,
    ):
        slot = taxonomy.setdefault(
            str(row["action"]), {"action": str(row["action"]), "entries": 0, "entities": []}
        )
        slot["entries"] += int(row["n"])
        slot["entities"].append(str(row["entity"]))
    return {
        "total_entries": int(total_row["n"]),
        "since": since,
        "until": until,
        "by_action": by_action,
        "busiest_actors": by_actor,
        "by_day": by_day,
        "taxonomy": [taxonomy[action] for action in sorted(taxonomy)],
    }
