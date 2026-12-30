"""Operations findings for ``doctor`` (chamber defrost schedules).

Split out of :mod:`frostline.backup_doctor_ops21` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a schedule shape the service would never have
stored, two enabled runs overlapping on one chamber anywhere in
the weekly cycle, a chamber the register does not know);
warnings mean operations need attention (an enabled run still
recorded against a decommissioned chamber, so the pattern reads
as live when nothing will ever run it).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: an upper-case chamber
# code, a whole-number weekday, a canonical HH:MM start, a
# 1-720 minute duration, a trimmed note, and a 0/1 enabled flag.
DEFROST_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM chamber_defrost_schedules WHERE "
    "updated_at < created_at "
    "OR chamber_code != trim(chamber_code) OR length(chamber_code) > 64 "
    "OR substr(chamber_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR chamber_code GLOB '*[^A-Z0-9._/-]*' "
    "OR typeof(weekday) != 'integer' OR weekday NOT BETWEEN 0 AND 6 "
    "OR starts_at NOT GLOB '[0-9][0-9]:[0-5][0-9]' "
    "OR substr(starts_at, 1, 2) > '23' "
    "OR typeof(duration_minutes) != 'integer' "
    "OR duration_minutes NOT BETWEEN 1 AND 720 "
    "OR note != trim(note) OR length(note) > 200 "
    "OR typeof(enabled) != 'integer' OR enabled NOT IN (0, 1) "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
# Weekly-cycle overlap between enabled runs on one chamber,
# Sunday spill into Monday included: a run is the half-open
# minute range [start, start + duration) on the 10080-minute
# cycle, so the pair is also judged shifted by one week.
DEFROST_OVERLAP_SQL = (
    "WITH runs AS ("
    "SELECT id, chamber_code, enabled, duration_minutes, "
    "weekday * 1440 + substr(starts_at, 1, 2) * 60 "
    "+ substr(starts_at, 4, 2) AS start_min "
    "FROM chamber_defrost_schedules) "
    "SELECT COUNT(*) FROM runs a "
    "JOIN runs b ON b.chamber_code = a.chamber_code "
    "AND b.id > a.id AND b.enabled = 1 "
    "AND ((b.start_min < a.start_min + a.duration_minutes "
    "AND b.start_min + b.duration_minutes > a.start_min) "
    "OR (b.start_min + 10080 < a.start_min + a.duration_minutes "
    "AND b.start_min + b.duration_minutes + 10080 > a.start_min) "
    "OR (b.start_min - 10080 < a.start_min + a.duration_minutes "
    "AND b.start_min + b.duration_minutes - 10080 > a.start_min)) "
    "WHERE a.enabled = 1"
)
DEFROST_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM chamber_defrost_schedules s "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM chambers c WHERE c.code = s.chamber_code)"
)
DEFROST_DECOMMISSIONED_SQL = (
    "SELECT COUNT(*) FROM chamber_defrost_schedules s "
    "JOIN chambers c ON c.code = s.chamber_code "
    "WHERE s.enabled = 1 AND c.status = 'decommissioned'"
)


def ops22_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Chamber defrost schedule findings."""
    del moment  # no age-based finding; the pattern is weekly
    check = _make_check(conn, add)
    if _table_exists(conn, "chamber_defrost_schedules"):
        orphan = f" + ({DEFROST_ORPHAN_SQL})" if _table_exists(conn, "chambers") else ""
        check(
            "error",
            "chamber_defrost_schedule_incoherent",
            "chamber defrost schedules whose timing, note, or stamps disagree, "
            "overlap another enabled run, or name an unknown chamber",
            f"SELECT ({DEFROST_INCOHERENT_SQL}) + ({DEFROST_OVERLAP_SQL}){orphan}",
        )
        if _table_exists(conn, "chambers"):
            check(
                "warning",
                "chamber_defrost_schedule_decommissioned",
                "enabled chamber defrost schedules on decommissioned chambers",
                DEFROST_DECOMMISSIONED_SQL,
            )
