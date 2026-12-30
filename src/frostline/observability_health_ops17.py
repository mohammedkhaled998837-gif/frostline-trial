"""Operations checks for the health verdict (units and holidays).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its table
is absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops17 import (
    HOLIDAY_INCOHERENT_SQL,
    HOLIDAY_ORPHAN_SITE_SQL,
    HOLIDAY_PAST_SQL,
    UNIT_INCOHERENT_SQL,
    UNIT_RETIRED_STALE_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops17_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Unit and holiday coherence plus long-stale entries."""
    del today  # the stale windows are timestamp/date based
    checks: list[dict[str, Any]] = []
    stale_before = format_ts(moment - timedelta(days=365))
    if _table_exists(conn, "units_of_measure"):
        incoherent = _count(conn, UNIT_INCOHERENT_SQL)
        stale = _count(conn, UNIT_RETIRED_STALE_SQL, (stale_before,))
        checks.append(
            _check(
                "units_alerts",
                "degraded" if incoherent or stale else "ok",
                f"{incoherent} unit(s) whose definition or stamps "
                f"disagree, {stale} retired over a year",
                incoherent_units=incoherent,
                stale_retired_units=stale,
            )
        )
    if _table_exists(conn, "holidays"):
        incoherent = _count(conn, HOLIDAY_INCOHERENT_SQL)
        if _table_exists(conn, "sites"):
            incoherent += _count(conn, HOLIDAY_ORPHAN_SITE_SQL)
        past = _count(conn, HOLIDAY_PAST_SQL, ((moment - timedelta(days=365)).date().isoformat(),))
        checks.append(
            _check(
                "holidays_alerts",
                "degraded" if incoherent or past else "ok",
                f"{incoherent} holiday(s) whose date or site disagree, "
                f"{past} one-off holiday(s) over a year past",
                incoherent_holidays=incoherent,
                past_holidays=past,
            )
        )
    return checks
