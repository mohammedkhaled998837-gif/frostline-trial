"""Operations findings for ``doctor`` (dock door blackouts).

Split out of :mod:`frostline.backup_doctor_ops20` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a blackout shape the service would never have
stored, two active windows overlapping on one door, a door the
register does not know); warnings mean operations need attention
(an active blackout that ended over a year ago and was never
cancelled, so the door's history still reads as blocked).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: an upper-case door
# code, whole-second UTC stamps, a spacing-collapsed reason,
# and cancellation stamps agreeing with the status.
BLACKOUT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM dock_door_blackouts WHERE "
    "updated_at < created_at "
    "OR door_code != trim(door_code) OR length(door_code) > 64 "
    "OR substr(door_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR door_code GLOB '*[^A-Z0-9._/-]*' "
    "OR ends_at <= starts_at "
    "OR julianday(ends_at) - julianday(starts_at) > 366 "
    "OR reason = '' OR reason != trim(reason) OR length(reason) > 200 "
    "OR reason GLOB '*  *' "
    "OR status NOT IN ('active', 'cancelled') "
    "OR (status = 'cancelled') != (cancelled_at != '') "
    "OR (status = 'cancelled') != (cancelled_by != '') "
    "OR cancelled_at != '' AND cancelled_at < created_at "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80 "
    "OR cancelled_by != trim(cancelled_by) OR length(cancelled_by) > 80"
)
BLACKOUT_OVERLAP_SQL = (
    "SELECT COUNT(*) FROM dock_door_blackouts a "
    "JOIN dock_door_blackouts b ON b.door_code = a.door_code "
    "AND b.id > a.id AND b.status = 'active' "
    "AND b.starts_at < a.ends_at AND b.ends_at > a.starts_at "
    "WHERE a.status = 'active'"
)
BLACKOUT_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM dock_door_blackouts b "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM dock_doors d WHERE d.code = b.door_code)"
)
BLACKOUT_STALE_SQL = (
    "SELECT COUNT(*) FROM dock_door_blackouts WHERE status = 'active' AND ends_at < ?"
)


def ops21_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Dock door blackout findings."""
    check = _make_check(conn, add)
    if _table_exists(conn, "dock_door_blackouts"):
        orphan = f" + ({BLACKOUT_ORPHAN_SQL})" if _table_exists(conn, "dock_doors") else ""
        check(
            "error",
            "dock_door_blackout_incoherent",
            "dock door blackouts whose window, reason, or stamps disagree, "
            "overlap another active blackout, or name an unknown door",
            f"SELECT ({BLACKOUT_INCOHERENT_SQL}) + ({BLACKOUT_OVERLAP_SQL}){orphan}",
        )
        check(
            "warning",
            "dock_door_blackout_stale",
            "active dock door blackouts that ended over a year ago",
            BLACKOUT_STALE_SQL,
            (format_ts(moment - timedelta(days=365)),),
        )
