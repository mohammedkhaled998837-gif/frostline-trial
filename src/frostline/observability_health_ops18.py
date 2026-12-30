"""Operations checks for the health verdict (FX reference rates).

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
from frostline.backup_doctor_ops18 import FX_RATE_INCOHERENT_SQL, FX_RATE_STALE_SQL
from frostline.observability_health_ops4 import _check


def ops18_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """FX reference-rate coherence plus long-stale pairs."""
    del today  # the stale window is date based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "fx_reference_rates"):
        incoherent = _count(conn, FX_RATE_INCOHERENT_SQL)
        stale = _count(
            conn, FX_RATE_STALE_SQL, ((moment - timedelta(days=365)).date().isoformat(),)
        )
        checks.append(
            _check(
                "fx_reference_rates_alerts",
                "degraded" if incoherent or stale else "ok",
                f"{incoherent} fx reference rate(s) whose pair, date, or "
                f"rate disagree, {stale} pair(s) with no rate in over a year",
                incoherent_rates=incoherent,
                stale_pairs=stale,
            )
        )
    return checks
