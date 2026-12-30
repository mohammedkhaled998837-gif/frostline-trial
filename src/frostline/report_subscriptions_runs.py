"""The due list and run ledger for report subscriptions.

An operator script polls :func:`due_subscriptions`, produces each
report with the existing ``report`` commands, sends it however the
site sends things, and calls :func:`mark_run` to ledger what was
covered. A run covers whole dates ending the day before its due
date; marking late stretches the period back to where the previous
run stopped, so ledger periods tile with no gaps and no overlaps
and one catch-up run settles every missed period at once.
``mark_run`` refuses while paused, before the due moment (a period
that has not finished cannot be reported as covered), and for a
period the ledger already covers. Two operators marking the same
run race on a guarded update; exactly one ledgers it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, DatabaseError, StateError
from frostline.report_subscriptions_common import moment, subscription_row
from frostline.report_subscriptions_schedule import next_due_after
from frostline.report_subscriptions_schema import require_report_subscriptions_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import actor_name, optional_text, require_pagination, where_clause

_audit = audit.entity_recorder("report_subscription", "report_subscription")


def _present_run(row: sqlite3.Row, subscription_name: str) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "subscription_id": int(row["subscription_id"]),
        "subscription_name": subscription_name,
        "period_start": str(row["period_start"]),
        "period_end": str(row["period_end"]),
        "format": str(row["format"]),
        "recipients": str(row["recipients"]).split(","),
        "note": str(row["note"]),
        "ran_at": str(row["ran_at"]),
        "ran_by": str(row["ran_by"]),
    }


def mark_run(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    at: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Ledger one run and advance the schedule past ``at``.

    Refused while paused or before the due moment. A late mark
    covers every missed period in one ledger row and lands the
    next due moment strictly after ``at``.
    """
    require_report_subscriptions_schema(conn)
    ran = moment(at, field="at")
    cleaned_note = optional_text(note, field="note", max_length=500)
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        if str(row["status"]) != "active":
            raise StateError(
                f"report subscription {row['name']!r} is paused; resume it before marking runs"
            )
        due_at = parse_ts(str(row["next_due_at"]))
        if ran < due_at:
            raise StateError(
                f"report subscription {row['name']!r} is not due until "
                f"{row['next_due_at']}; the period has not finished yet"
            )
        start, end = _covered_period(conn, row)
        last_end = last_period_end(conn, subscription_id)
        if last_end is not None and end <= last_end:
            raise StateError(
                f"report subscription {row['name']!r} already has runs covering "
                f"through {last_end.isoformat()}; nothing new is due yet"
            )
        next_due = next_due_after(
            str(row["cadence"]),
            after=ran,
            send_time=str(row["send_time"]),
            weekday=None if row["weekday"] is None else int(row["weekday"]),
            day_of_month=None if row["day_of_month"] is None else int(row["day_of_month"]),
        )
        cursor = conn.execute(
            "UPDATE report_subscriptions SET next_due_at = ?, last_run_at = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ? AND next_due_at = ? "
            "AND status = 'active'",
            (
                format_ts(next_due),
                format_ts(ran),
                format_ts(ran),
                actor_name(actor),
                subscription_id,
                str(row["next_due_at"]),
            ),
        )
        if cursor.rowcount != 1:
            raise ConflictError(
                f"report subscription {row['name']!r} was already marked run for this period"
            )
        run_cursor = conn.execute(
            "INSERT INTO report_subscription_runs (subscription_id, period_start, "
            "period_end, format, recipients, note, ran_at, ran_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                subscription_id,
                start.isoformat(),
                end.isoformat(),
                str(row["format"]),
                str(row["recipients"]),
                cleaned_note,
                format_ts(ran),
                actor_name(actor),
            ),
        )
        run_id = int(run_cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "run_recorded",
            subscription_id,
            {
                "name": str(row["name"]),
                "report_kind": str(row["report_kind"]),
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
                "next_due_at": format_ts(next_due),
            },
        )
        run_row = fetch_one(conn, "SELECT * FROM report_subscription_runs WHERE id = ?", (run_id,))
        if run_row is None:  # just inserted in this transaction
            raise DatabaseError("report subscription run vanished after insert")
        result = _present_run(run_row, str(row["name"]))
        result["next_due_at"] = format_ts(next_due)
    return result


def list_runs(
    conn: sqlite3.Connection,
    *,
    subscription_id: int | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Run ledger, newest first, optionally for one subscription."""
    require_report_subscriptions_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if subscription_id is not None:
        subscription_row(conn, subscription_id)
        clauses.append("r.subscription_id = ?")
        params.append(subscription_id)
    rows = fetch_all(
        conn,
        "SELECT r.*, s.name AS subscription_name FROM report_subscription_runs r "  # noqa: S608
        "JOIN report_subscriptions s ON s.id = r.subscription_id "
        f"{where_clause(clauses)} ORDER BY r.ran_at DESC, r.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present_run(row, str(row["subscription_name"])) for row in rows]


# The due list lives in report_subscriptions_due (size seam);
# re-exported here so callers keep one import. ``mark_run`` above
# reads ``_covered_period`` and ``last_period_end`` from this
# module at call time, so the names must be bound here.
from frostline.report_subscriptions_due import _covered_period as _covered_period  # noqa: E402, PLC0414
from frostline.report_subscriptions_due import due_subscriptions as due_subscriptions  # noqa: E402, PLC0414
from frostline.report_subscriptions_due import last_period_end as last_period_end  # noqa: E402, PLC0414
