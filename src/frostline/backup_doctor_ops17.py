"""Operations findings for ``doctor`` (units and holidays).

Split out of :mod:`frostline.backup_doctor_ops16` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a redefined base unit, a retired stamp that
disagrees with the status, a holiday pinned to a site that does
not exist); warnings mean operations need attention (units
retired over a year ago that still clutter the registry, one-off
holidays long past that no calendar will show again).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
UNIT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM units_of_measure WHERE "
    "updated_at < created_at "
    "OR dimension NOT IN ('mass', 'volume', 'count') "
    "OR status NOT IN ('active', 'retired') "
    "OR factor_num <= 0 OR factor_den <= 0 "
    "OR factor_num > 1000000000000000 OR factor_den > 1000000000000000 "
    "OR code != trim(code) OR length(code) > 16 "
    "OR substr(code, 1, 1) NOT GLOB '[A-Za-z]' "
    "OR code GLOB '*[^A-Za-z0-9._/-]*' "
    "OR name != trim(name) OR name LIKE '%  %' "
    "OR (lower(code) = 'kg' AND (dimension != 'mass' "
    "OR factor_num != 1 OR factor_den != 1)) "
    "OR (lower(code) = 'l' AND (dimension != 'volume' "
    "OR factor_num != 1 OR factor_den != 1)) "
    "OR (lower(code) = 'ea' AND (dimension != 'count' "
    "OR factor_num != 1 OR factor_den != 1)) "
    "OR (status = 'retired') <> (retired_at <> '') "
    "OR (status = 'active' AND retired_reason <> '') "
    "OR (retired_at <> '' AND (retired_at < created_at "
    "OR retired_at > updated_at)) "
    "OR (status = 'retired' AND lower(code) IN ('kg', 'l', 'ea'))"
)
UNIT_RETIRED_STALE_SQL = (
    "SELECT COUNT(*) FROM units_of_measure WHERE status = 'retired' AND retired_at < ?"
)
HOLIDAY_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM holidays WHERE "
    "updated_at < created_at "
    "OR recurring NOT IN (0, 1) "
    "OR name != trim(name) OR name LIKE '%  %' "
    "OR date(holiday_date) IS NULL "
    "OR date(holiday_date) <> holiday_date "
    "OR site_code != trim(site_code) "
    "OR site_code <> upper(site_code)"
)
# A site holiday whose site is gone shows on no calendar; judged
# only when the sites register is present to judge against.
HOLIDAY_ORPHAN_SITE_SQL = (
    "SELECT COUNT(*) FROM holidays h WHERE h.site_code <> '' "
    "AND NOT EXISTS (SELECT 1 FROM sites s WHERE s.code = h.site_code)"
)
HOLIDAY_PAST_SQL = "SELECT COUNT(*) FROM holidays WHERE recurring = 0 AND holiday_date < ?"


def ops17_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Unit and holiday findings."""
    check = _make_check(conn, add)
    stale_before = format_ts(moment - timedelta(days=365))
    if _table_exists(conn, "units_of_measure"):
        check(
            "error",
            "unit_incoherent",
            "units whose definition, factor, or retired stamps disagree",
            UNIT_INCOHERENT_SQL,
        )
        check(
            "warning",
            "unit_retired_stale",
            "units retired over a year ago; confirm nothing still names them",
            UNIT_RETIRED_STALE_SQL,
            (stale_before,),
        )
    if _table_exists(conn, "holidays"):
        orphan = f" + ({HOLIDAY_ORPHAN_SITE_SQL})" if _table_exists(conn, "sites") else ""
        check(
            "error",
            "holiday_incoherent",
            "holidays whose date, site, or stamps disagree",
            f"SELECT ({HOLIDAY_INCOHERENT_SQL}){orphan}",
        )
        check(
            "warning",
            "holiday_past",
            "one-off holidays over a year past; they show on no calendar",
            HOLIDAY_PAST_SQL,
            ((moment - timedelta(days=365)).date().isoformat(),),
        )
