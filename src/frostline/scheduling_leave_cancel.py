"""Cancelling leave: restore roster entries, reverse the debit.

Split from :mod:`frostline.scheduling_requests` at the size seam;
that module re-exports ``cancel_leave`` so callers see one
scheduling-requests module. The leave audit recorder lives here
with the cancellation and is re-exported there for the decision
stamp that shares it.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError
from frostline.scheduling_balances import ledger_entry
from frostline.scheduling_common import CancelKwargs, overlapping_entry
from frostline.scheduling_leave_requests import _require_leave, leave_record
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = ["cancel_leave"]

_audit_leave = audit.entity_recorder("scheduling_leave_request", "scheduling.leave")


def cancel_leave(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[CancelKwargs]
) -> dict[str, Any]:
    """Cancel pending or approved leave.

    Cancelling approved leave reverses the balance debit and
    restores exactly the roster entries it marked — unless another
    scheduled entry now overlaps a restored entry, which is named
    and refused so the operator resolves the clash first.
    """
    require_scheduling_schema(conn)
    clean_reason = optional_text(kwargs.get("reason", ""), field="reason")
    actor = kwargs.get("actor")
    with db_module.transaction(conn):
        row = _require_leave(conn, number)
        if row["status"] in ("rejected", "cancelled"):
            raise StateError(f"leave {row['number']} is {row['status']} and cannot be cancelled")
        if row["status"] == "approved":
            marked = conn.execute(
                "SELECT * FROM scheduling_roster_entries WHERE leave_request_id = ? "
                "ORDER BY starts_at",
                (int(row["id"]),),
            ).fetchall()
            for entry in marked:
                clash = overlapping_entry(
                    conn,
                    worker_id=int(entry["worker_id"]),
                    starts_at=str(entry["starts_at"]),
                    ends_at=str(entry["ends_at"]),
                )
                if clash is not None:
                    raise ConflictError(
                        f"restoring roster entry {int(entry['id'])} would overlap "
                        f"entry {int(clash['id'])} scheduled since the leave was "
                        "approved; cancel that entry first"
                    )
            # Leave entries are generated without an overlap check, so
            # two marked entries can overlap each other; restoring
            # both would break the one-scheduled-entry-at-a-time rule.
            for index, entry in enumerate(marked):
                for other in marked[index + 1 :]:
                    if int(other["worker_id"]) != int(entry["worker_id"]):
                        continue
                    if str(entry["starts_at"]) < str(other["ends_at"]) and str(
                        other["starts_at"]
                    ) < str(entry["ends_at"]):
                        raise ConflictError(
                            f"restoring roster entries {int(entry['id'])} and "
                            f"{int(other['id'])} would overlap each other; "
                            "resolve the roster first"
                        )
            conn.execute(
                "UPDATE scheduling_roster_entries SET status = 'scheduled', "
                "leave_request_id = NULL WHERE leave_request_id = ?",
                (int(row["id"]),),
            )
            ledger_entry(
                conn,
                worker_id=int(row["worker_id"]),
                kind=str(row["kind"]),
                entry_kind="reversal",
                minutes=int(row["minutes"]),
                leave_request_id=int(row["id"]),
                note=f"cancelled leave {row['number']}",
                actor=actor,
            )
        conn.execute(
            "UPDATE scheduling_leave_requests SET status = 'cancelled', decided_at = ?, "
            "decision_reason = ? WHERE id = ?",
            (now_ts(), clean_reason, int(row["id"])),
        )
        _audit_leave(
            conn,
            actor,
            "cancelled",
            int(row["id"]),
            {"number": row["number"], "reason": clean_reason},
        )
        return leave_record(conn, _require_leave(conn, str(row["number"])))
