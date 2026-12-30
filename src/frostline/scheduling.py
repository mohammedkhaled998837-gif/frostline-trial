"""Workforce scheduling: rota patterns, assignments, roster entries.

The labour unit records shifts actually worked and pays them; this
module plans who is *meant* to work when. The two meet only through
the shared worker roster — scheduling never writes labour shifts,
and a roster entry is a plan, not evidence of attendance.

Semantics, in one place:

- A pattern is an immutable cycle of work/rest days. Day 0 of the
  cycle is the assignment's anchor date (``starts_on``), so two
  workers on the same pattern can be out of phase with each other.
- Generating a roster expands a pattern into explicit entries over
  a date range. Generation is idempotent per assignment and date:
  re-running a range creates only what is missing and reports what
  it skipped and why (rest day, already generated, overlap with
  another entry, covered by approved leave). A day covered by
  approved leave still gets its entry, marked ``leave`` and linked
  to the request, so the roster shows the gap instead of hiding it.
- A worker cannot hold two overlapping ``scheduled`` entries, and
  cannot hold overlapping active assignments. Both guards are
  judged inside the write transaction.
- Entries snapshot start, duration, break, and role from the
  pattern day, so retiring a pattern never rewrites a roster that
  was already published from it. A retired pattern takes no new
  assignments and generates no new entries.
- Night work is ordinary: a work day starting at 22:00 for eight
  hours ends at 06:00 the next calendar day, and ``work_date``
  stays the date the shift starts.

Swap requests, time off, and balances live in
``scheduling_requests``; coverage lives in ``scheduling_reports``;
rota patterns live in ``scheduling_patterns``; the assignment
lifecycle (assign and end) lives in
``scheduling_assignment_lifecycle``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.labour import worker_filter
from frostline.scheduling_common import (
    ASSIGNMENT_STATUSES,
    DAY_KINDS,
    ENTRY_STATUSES,
    PATTERN_STATUSES,
    assignment_record,
    entry_record,
    pattern_record,
    require_assignment,
    require_entry,
    require_pattern,
)
from frostline.scheduling_roster import (
    add_roster_entry,
    cancel_roster_entry,
    generate_roster,
    get_roster_entry,
    list_roster_entries,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.validation import capped_limit, choice_clause, presented_capped

__all__ = [
    "ASSIGNMENT_STATUSES",
    "DAY_KINDS",
    "ENTRY_STATUSES",
    "PATTERN_STATUSES",
    "add_roster_entry",
    "assign_pattern",
    "assignment_record",
    "cancel_roster_entry",
    "create_pattern",
    "end_assignment",
    "entry_record",
    "generate_roster",
    "get_assignment",
    "get_pattern",
    "get_roster_entry",
    "list_assignments",
    "list_patterns",
    "list_roster_entries",
    "pattern_record",
    "require_assignment",
    "require_entry",
    "require_pattern",
    "retire_pattern",
]


def get_assignment(conn: sqlite3.Connection, assignment_id: int) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return assignment_record(conn, require_assignment(conn, assignment_id))


def list_assignments(
    conn: sqlite3.Connection,
    *,
    worker_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_scheduling_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    worker_filter(conn, clauses, params, worker_code)
    choice_clause(clauses, params, "status", status, ASSIGNMENT_STATUSES, field="status")
    return presented_capped(
        conn,
        "SELECT * FROM scheduling_assignments",
        clauses,
        params,
        order_by="starts_on, id",
        limit=limit,
        present=lambda row: assignment_record(conn, row),
    )


# Assignment lifecycle lives in ``scheduling_assignment_lifecycle``
# (split for size); re-exported here so callers see one scheduling
# module.
from frostline.scheduling_assignment_lifecycle import (  # noqa: E402
    _audit_assignment,  # noqa: F401
    assign_pattern,
    end_assignment,
)

# Rota patterns live in ``scheduling_patterns`` (split for size);
# re-exported here so callers see one scheduling module.
from frostline.scheduling_patterns import (  # noqa: E402
    _audit_pattern,  # noqa: F401
    _clean_day,  # noqa: F401
    create_pattern,
    get_pattern,
    list_patterns,
    retire_pattern,
)
