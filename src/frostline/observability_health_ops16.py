"""Operations checks for the health verdict (saved views).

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
from frostline.backup_doctor_ops16 import (
    SAVED_VIEW_DEFAULT_INCOHERENT_SQL,
    SAVED_VIEW_INCOHERENT_SQL,
    SAVED_VIEW_STALE_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops16_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Saved-view coherence and long-untouched views."""
    del today  # the stale window is timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "saved_views"):
        incoherent = _count(conn, SAVED_VIEW_INCOHERENT_SQL) + _count(
            conn, SAVED_VIEW_DEFAULT_INCOHERENT_SQL
        )
        stale = _count(conn, SAVED_VIEW_STALE_SQL, (format_ts(moment - timedelta(days=365)),))
        checks.append(
            _check(
                "saved_views_alerts",
                "degraded" if incoherent or stale else "ok",
                f"{incoherent} saved view(s) whose entity, filter, or "
                f"flags disagree, {stale} untouched over a year",
                incoherent_saved_views=incoherent,
                stale_saved_views=stale,
            )
        )
    return checks
