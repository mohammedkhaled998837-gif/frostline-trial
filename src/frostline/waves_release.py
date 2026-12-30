"""Wave release: reserving member orders and raising the pick task.

Split from :mod:`frostline.waves` at the release seam. Release is
where a planned wave meets the order allocation model: draft members
confirm through the plain order path in their own transactions,
failures are recorded per order without blocking the rest, and the
outcome write re-reads fresh state so a concurrent release cannot
mark a reserved order failed. Re-exported from
:mod:`frostline.waves` so callers keep one import point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db, labour_tasks, orders
from frostline.errors import FrostlineError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import require_int_range
from frostline.waves_common import (
    _member_units,
    _members,
    _sync_wave,
    _wave_dict,
    _wave_row,
    audit_wave,
)
from frostline.waves_schema import require_waves_schema

MINUTES_PER_STOP = 5
MIN_TASK_MINUTES = 15

__all__ = ["release_wave"]


def _labour_tables_present(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM sqlite_master WHERE type = 'table' AND name = 'labour_tasks'"
    ).fetchone()
    return row is not None and int(row["n"]) > 0


def _raise_labour_task(
    conn: sqlite3.Connection,
    wave: sqlite3.Row,
    *,
    planned_minutes: int | None,
    actor: str | None,
) -> str:
    """Raise the wave's pick task when labour exists; return its number.

    The claim, the task creation, and the link all run in one write
    transaction, so two concurrent releases cannot raise two tasks:
    the loser re-reads the wave inside the transaction and finds the
    winner's task number already recorded.
    """
    with db.transaction(conn):
        fresh = _wave_row(conn, str(wave["number"]))
        if fresh["labour_task_number"] or not _labour_tables_present(conn):
            return str(fresh["labour_task_number"])
        stops = conn.execute(
            "SELECT COUNT(DISTINCT a.location_id) AS n FROM allocations a "
            "JOIN order_lines ol ON ol.id = a.order_line_id "
            "JOIN wave_orders wo ON wo.order_id = ol.order_id "
            "WHERE wo.wave_id = ? AND wo.status IN ('reserved', 'picking') "
            "AND a.status = 'reserved'",
            (fresh["id"],),
        ).fetchone()
        if int(stops["n"]) == 0:
            return ""
        minutes = planned_minutes or max(MIN_TASK_MINUTES, int(stops["n"]) * MINUTES_PER_STOP)
        task = labour_tasks.create_task(
            conn,
            kind="pick",
            title=f"Pick wave {fresh['number']}",
            planned_minutes=minutes,
            reference_kind="manual",
            reference_code=str(fresh["number"]),
            actor=actor,
        )
        conn.execute(
            "UPDATE picking_waves SET labour_task_number = ? WHERE id = ?",
            (task["number"], fresh["id"]),
        )
        return str(task["number"])


def _record_release_outcome(
    conn: sqlite3.Connection,
    wave: sqlite3.Row,
    member: sqlite3.Row,
    failure: str,
    *,
    actor: str | None,
) -> tuple[str, str]:
    """Write one member's release outcome from fresh state; return it.

    Re-reads inside the write transaction: a concurrent release may
    have confirmed (or an operator may have packed/shipped) this
    order since the release snapshot, and that fresher state wins
    over this release's stale failure.
    """
    with db.transaction(conn):
        fresh = next(
            m for m in _members(conn, int(wave["id"])) if int(m["id"]) == int(member["id"])
        )
        if fresh["status"] in ("reserved", "picking", "done"):
            outcome = "already_reserved"
            failure = ""
        elif fresh["order_status"] in ("packed", "shipped", "delivered"):
            conn.execute(
                "UPDATE wave_orders SET status = 'done', failure_reason = '' WHERE id = ?",
                (member["id"],),
            )
            outcome = "reserved"
            failure = ""
        elif failure and fresh["order_status"] in ("confirmed", "picking"):
            conn.execute(
                "UPDATE wave_orders SET status = 'reserved', failure_reason = '', "
                "reserved_at = ? WHERE id = ?",
                (now_ts(), member["id"]),
            )
            outcome = "reserved"
            failure = ""
        elif fresh["order_status"] == "cancelled":
            failure = failure or "order was cancelled before release"
            conn.execute(
                "UPDATE wave_orders SET status = 'failed', failure_reason = ? WHERE id = ?",
                (failure, member["id"]),
            )
            outcome = "failed"
        elif failure:
            conn.execute(
                "UPDATE wave_orders SET status = 'failed', failure_reason = ? WHERE id = ?",
                (failure, member["id"]),
            )
            outcome = "failed"
        else:
            conn.execute(
                "UPDATE wave_orders SET status = 'reserved', failure_reason = '', "
                "reserved_at = ? WHERE id = ?",
                (now_ts(), member["id"]),
            )
            outcome = "reserved"
        if outcome != "already_reserved":
            audit_wave(
                conn,
                actor,
                "order_failed" if outcome == "failed" else "order_reserved",
                wave["number"],
                {"order": member["order_reference"], "reason": failure},
            )
    return outcome, failure


def release_wave(
    conn: sqlite3.Connection,
    number: str,
    *,
    override_credit: bool = False,
    planned_minutes: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reserve every member order, reporting per-order failures.

    Draft members confirm through the plain order path, each in its
    own transaction, so one failure neither blocks nor rolls back
    the rest of the wave. Safe to call again on a released wave to
    retry failed members.
    """
    require_waves_schema(conn)
    if not isinstance(override_credit, bool):
        raise ValidationError(f"override credit must be true or false, got {override_credit!r}")
    if planned_minutes is not None:
        require_int_range(planned_minutes, field="planned minutes", minimum=1, maximum=10080)
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] not in ("planned", "released"):
            raise StateError(
                f"wave {wave['number']} is {wave['status']}; only planned or "
                "released waves can be released"
            )
        members = [m for m in _members(conn, int(wave["id"])) if m["status"] != "removed"]
        if not members:
            raise StateError(f"wave {wave['number']} has no orders to release")
        conn.execute(
            "UPDATE picking_waves SET status = 'released', "
            "released_at = CASE WHEN released_at = '' THEN ? ELSE released_at END "
            "WHERE id = ?",
            (now_ts(), wave["id"]),
        )
        audit_wave(conn, actor, "release", wave["number"], {"orders": len(members)})
    outcomes: list[dict[str, Any]] = []
    for member in members:
        if member["status"] in ("reserved", "picking", "done"):
            outcomes.append({"order": member["order_reference"], "outcome": "already_reserved"})
            continue
        failure = ""
        if member["order_status"] == "draft":
            try:
                orders.confirm_order(
                    conn,
                    str(member["order_reference"]),
                    override_credit=override_credit,
                    actor=actor,
                )
            except FrostlineError as exc:
                failure = str(exc)
        elif member["order_status"] == "cancelled":
            failure = "order was cancelled before release"
        outcome, failure = _record_release_outcome(conn, wave, member, failure, actor=actor)
        units = _member_units(conn, int(member["order_id"]))
        outcomes.append(
            {
                "order": member["order_reference"],
                "outcome": outcome,
                "reason": failure,
                "qty_short": max(
                    0, units["qty_ordered"] - units["qty_picked"] - units["qty_reserved"]
                )
                if outcome != "failed"
                else units["qty_ordered"],
            }
        )
    with db.transaction(conn):
        _sync_wave(conn, _wave_row(conn, number), actor=actor)
    wave = _wave_row(conn, number)
    task_number = _raise_labour_task(conn, wave, planned_minutes=planned_minutes, actor=actor)
    result = _wave_dict(conn, _wave_row(conn, number))
    result["release_outcomes"] = outcomes
    result["labour_task_number"] = task_number
    return result
