"""Operations findings for ``doctor`` (dock door maintenance windows).

Split out of :mod:`frostline.backup_doctor_ops24` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a window shape the service would never have
stored, two scheduled windows overlapping on one door, a door
the register does not know); warnings mean operations need
attention (a scheduled window that ended over a year ago and
was never closed, so the door's history still reads as under
maintenance).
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
# code, whole-second UTC stamps at most 92 days apart, a
# spacing-collapsed work description and contractor, an
# optional work-order code, and closing stamps agreeing with
# the status and with the last update.
DOORMAINT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM dock_door_maintenance_windows WHERE "
    "updated_at < created_at "
    "OR door_code != trim(door_code) OR length(door_code) > 64 "
    "OR substr(door_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR door_code GLOB '*[^A-Z0-9._/-]*' "
    "OR ends_at <= starts_at "
    "OR julianday(ends_at) - julianday(starts_at) > 92 "
    "OR work = '' OR work != trim(work) OR length(work) > 200 "
    "OR work GLOB '*  *' "
    "OR contractor != trim(contractor) OR length(contractor) > 120 "
    "OR contractor GLOB '*  *' "
    "OR length(work_order) > 64 "
    "OR work_order != '' AND (substr(work_order, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR work_order GLOB '*[^A-Z0-9._/-]*') "
    "OR status NOT IN ('scheduled', 'completed', 'cancelled') "
    "OR (status != 'scheduled') != (closed_at != '') "
    "OR (status != 'scheduled') != (closed_by != '') "
    "OR closed_at != '' AND closed_at < created_at "
    "OR closed_at != '' AND closed_at != updated_at "
    "OR closed_by != '' AND closed_by != updated_by "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80 "
    "OR closed_by != trim(closed_by) OR length(closed_by) > 80"
)
DOORMAINT_OVERLAP_SQL = (
    "SELECT COUNT(*) FROM dock_door_maintenance_windows a "
    "JOIN dock_door_maintenance_windows b ON b.door_code = a.door_code "
    "AND b.id > a.id AND b.status = 'scheduled' "
    "AND b.starts_at < a.ends_at AND b.ends_at > a.starts_at "
    "WHERE a.status = 'scheduled'"
)
DOORMAINT_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM dock_door_maintenance_windows w "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM dock_doors d WHERE d.code = w.door_code)"
)
DOORMAINT_STALE_SQL = (
    "SELECT COUNT(*) FROM dock_door_maintenance_windows WHERE status = 'scheduled' AND ends_at < ?"
)


def ops25_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Dock door maintenance window findings."""
    check = _make_check(conn, add)
    if _table_exists(conn, "dock_door_maintenance_windows"):
        orphan = f" + ({DOORMAINT_ORPHAN_SQL})" if _table_exists(conn, "dock_doors") else ""
        check(
            "error",
            "dock_door_maintenance_incoherent",
            "dock door maintenance windows whose window, work, or stamps "
            "disagree, overlap another scheduled window, or name an "
            "unknown door",
            f"SELECT ({DOORMAINT_INCOHERENT_SQL}) + ({DOORMAINT_OVERLAP_SQL}){orphan}",
        )
        check(
            "warning",
            "dock_door_maintenance_stale",
            "scheduled dock door maintenance windows that ended over a year ago",
            DOORMAINT_STALE_SQL,
            (format_ts(moment - timedelta(days=365)),),
        )
