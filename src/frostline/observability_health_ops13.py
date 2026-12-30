"""Operations checks for the health verdict (operators, flags).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops13 import (
    CLOSED_OVERRIDE_SQL,
    LOCKED_OPERATOR_SQL,
    ORPHAN_OVERRIDE_SQL,
    RESTORED_OPERATOR_SQL,
)
from frostline.interchange_import_operators import RESTORED_HASH_PREFIX
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops13_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Operator credential/lockout and feature-flag red flags."""
    del today  # the operator windows are timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "operators"):
        not_restored = _count(conn, RESTORED_OPERATOR_SQL, (RESTORED_HASH_PREFIX + "%",))
        locked = _count(conn, LOCKED_OPERATOR_SQL, (format_ts(moment),))
        checks.append(
            _check(
                "operators_alerts",
                "degraded" if not_restored or locked else "ok",
                f"{not_restored} operator(s) restored without a "
                f"password to reset, {locked} locked out",
                credential_not_restored=not_restored,
                locked_operators=locked,
            )
        )
    if _table_exists(conn, "feature_flags"):
        orphan = (
            _count(conn, ORPHAN_OVERRIDE_SQL)
            if _table_exists(conn, "feature_flag_overrides")
            and _table_exists(conn, "sites")
            and _table_exists(conn, "customers")
            else 0
        )
        closed = (
            _count(conn, CLOSED_OVERRIDE_SQL)
            if _table_exists(conn, "feature_flag_overrides")
            and _table_exists(conn, "sites")
            and _table_exists(conn, "customers")
            else 0
        )
        checks.append(
            _check(
                "feature_flags_alerts",
                "degraded" if orphan or closed else "ok",
                f"{orphan} flag override(s) naming a missing "
                f"subject, {closed} pinned to a closed subject",
                orphan_overrides=orphan,
                closed_subject_overrides=closed,
            )
        )
    return checks
