"""Picking wave coherence check for snapshot import.

Split from :mod:`frostline.interchange_import_waves` (which keeps
the wave and member handlers) so each module stays reviewable.
After members land, wave/member coherence is checked as a whole:
a completed wave's members are done or removed with at least one
done, a cancelled wave's members are all removed, and a planned
wave holds only pending or removed members.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.interchange_import_common import _existing_row

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def validate_wave_coherence(imp: _Importer, wave_rows: list[Any], member_rows: list[Any]) -> None:
    """Wave status against its members, once every member has landed."""
    numbers = {
        str(row.get("number", "")).strip().upper() for row in wave_rows if isinstance(row, dict)
    } | {
        str(row.get("wave_number", "")).strip().upper()
        for row in member_rows
        if isinstance(row, dict)
    }
    for number in sorted(numbers):
        wave = _existing_row(imp.conn, "picking_waves", "number", number)
        if wave is None:
            continue
        members = imp.conn.execute(
            "SELECT status FROM wave_orders WHERE wave_id = ?", (int(wave["id"]),)
        ).fetchall()
        statuses = [str(member["status"]) for member in members]
        status = str(wave["status"])
        problem = ""
        if status == "completed" and (
            not any(member == "done" for member in statuses)
            or any(member not in ("done", "removed") for member in statuses)
        ):
            problem = "a completed wave needs a done member and no open members"
        elif status == "cancelled" and any(member != "removed" for member in statuses):
            problem = "a cancelled wave's members are all removed"
        elif status == "planned" and any(
            member not in ("pending", "removed") for member in statuses
        ):
            problem = "a planned wave holds only pending or removed members"
        if problem:
            imp.errors.append(
                {
                    "entity": "picking_waves",
                    "key": number,
                    "error": f"wave {number} is {status} but {problem}",
                }
            )
