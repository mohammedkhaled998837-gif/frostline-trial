"""Operations checks for the health verdict (contacts).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops15 import (
    CONTACT_ARCHIVED_STALE_SQL,
    CONTACT_INCOHERENT_SQL,
    CONTACT_POSITION_INCOHERENT_SQL,
    CONTACT_TAG_INCOHERENT_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops15_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Contact coherence and long-archived contacts."""
    del today  # the archived window is timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "contacts"):
        incoherent = 0
        if _table_exists(conn, "contact_methods") and _table_exists(conn, "contact_tags"):
            incoherent = (
                _count(conn, CONTACT_INCOHERENT_SQL)
                + _count(conn, CONTACT_POSITION_INCOHERENT_SQL)
                + _count(conn, CONTACT_TAG_INCOHERENT_SQL)
            )
        stale = _count(conn, CONTACT_ARCHIVED_STALE_SQL, (format_ts(moment - timedelta(days=365)),))
        checks.append(
            _check(
                "contacts_alerts",
                "degraded" if incoherent or stale else "ok",
                f"{incoherent} contact(s) whose channels, positions, "
                f"or tags disagree, {stale} archived over a year",
                incoherent_contacts=incoherent,
                archived_stale_contacts=stale,
            )
        )
    return checks
