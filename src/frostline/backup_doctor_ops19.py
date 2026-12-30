"""Operations findings for ``doctor`` (site opening hours).

Split out of :mod:`frostline.backup_doctor_ops18` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a profile pinned to a site the register does not
know, a time zone or window the service would never have stored,
a window whose profile is missing so its times have no zone to
be read in); warnings mean operations need attention (a profile
with no open day at all, so the site reads closed all week).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: an upper-case site code,
# an IANA zone name (no spaces, at most 64 characters), trimmed
# note and actors, and canonical HH:MM windows -- 24:00 as a
# close only, never an empty window. Whether a zone name is a
# real IANA name is the service's fail-closed judgement, not SQL.
SITE_HOURS_PROFILE_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM site_hours_profiles WHERE "
    "updated_at < created_at "
    "OR site_code != trim(site_code) OR length(site_code) > 64 "
    "OR substr(site_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR site_code GLOB '*[^A-Z0-9._/-]*' "
    "OR timezone = '' OR timezone != trim(timezone) "
    "OR length(timezone) > 64 OR timezone GLOB '*[^A-Za-z0-9/_+-]*' "
    "OR note != trim(note) OR length(note) > 500 "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
SITE_HOURS_PROFILE_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM site_hours_profiles p "
    "WHERE NOT EXISTS (SELECT 1 FROM sites s WHERE s.code = p.site_code)"
)
SITE_OPENING_HOURS_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM site_opening_hours WHERE "
    "updated_at < created_at "
    "OR site_code != trim(site_code) OR length(site_code) > 64 "
    "OR substr(site_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR site_code GLOB '*[^A-Z0-9._/-]*' "
    "OR typeof(weekday) != 'integer' OR weekday NOT BETWEEN 0 AND 6 "
    "OR opens_at NOT GLOB '[0-2][0-9]:[0-5][0-9]' OR opens_at > '23:59' "
    "OR closes_at NOT GLOB '[0-2][0-9]:[0-5][0-9]' OR closes_at > '24:00' "
    "OR opens_at = closes_at "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
SITE_OPENING_HOURS_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM site_opening_hours h "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM site_hours_profiles p WHERE p.site_code = h.site_code)"
)
SITE_HOURS_PROFILE_EMPTY_SQL = (
    "SELECT COUNT(*) FROM site_hours_profiles p "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM site_opening_hours h WHERE h.site_code = p.site_code)"
)


def ops19_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Site opening-hours findings."""
    del moment  # the checks are shape based, not age based
    check = _make_check(conn, add)
    if _table_exists(conn, "site_hours_profiles"):
        orphan = f" + ({SITE_HOURS_PROFILE_ORPHAN_SQL})" if _table_exists(conn, "sites") else ""
        check(
            "error",
            "site_hours_profile_incoherent",
            "site hours profiles whose site, time zone, or stamps disagree",
            f"SELECT ({SITE_HOURS_PROFILE_INCOHERENT_SQL}){orphan}",
        )
        if _table_exists(conn, "site_opening_hours"):
            check(
                "warning",
                "site_hours_profile_empty",
                "site hours profiles with no open day, closed all week",
                SITE_HOURS_PROFILE_EMPTY_SQL,
            )
    if _table_exists(conn, "site_opening_hours"):
        orphan = (
            f" + ({SITE_OPENING_HOURS_ORPHAN_SQL})"
            if _table_exists(conn, "site_hours_profiles")
            else ""
        )
        check(
            "error",
            "site_opening_hours_incoherent",
            "site opening windows whose weekday, times, or stamps disagree",
            f"SELECT ({SITE_OPENING_HOURS_INCOHERENT_SQL}){orphan}",
        )
