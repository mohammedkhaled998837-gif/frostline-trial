"""Operations findings for ``doctor`` (chamber energy budgets).

Split out of :mod:`frostline.backup_doctor_ops23` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a budget shape the service would never have
stored, a case-fold twin identity, or a chamber the register
does not know); warnings mean operations need attention (an
enabled budget still recorded against a decommissioned chamber,
so the ceiling reads as live when the chamber will never run
again).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: an upper-case chamber
# code, a real YYYY-MM month, a 1-10^12 milli-kWh ceiling, a
# 1-200 alert percent, a trimmed note, and a 0/1 flag.
CHAMBERBUDGET_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM chamber_energy_budgets WHERE "
    "updated_at < created_at "
    "OR chamber_code != trim(chamber_code) OR length(chamber_code) > 64 "
    "OR substr(chamber_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR chamber_code GLOB '*[^A-Z0-9._/-]*' "
    "OR period_month NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]' "
    "OR substr(period_month, 1, 4) = '0000' "
    "OR substr(period_month, 6, 2) NOT BETWEEN '01' AND '12' "
    "OR typeof(budget_milli_kwh) != 'integer' "
    "OR budget_milli_kwh NOT BETWEEN 1 AND 1000000000000 "
    "OR typeof(alert_percent) != 'integer' "
    "OR alert_percent NOT BETWEEN 1 AND 200 "
    "OR note != trim(note) OR length(note) > 200 "
    "OR typeof(enabled) != 'integer' OR enabled NOT IN (0, 1) "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
# The unique index is case-sensitive, so a hand edit can park a
# case-fold twin beside the canonical identity; the service
# refuses those as duplicate identity rows.
CHAMBERBUDGET_TWIN_SQL = (
    "SELECT COUNT(*) FROM chamber_energy_budgets a WHERE EXISTS ("
    "SELECT 1 FROM chamber_energy_budgets b "
    "WHERE b.id != a.id AND upper(b.chamber_code) = upper(a.chamber_code) "
    "AND b.period_month = a.period_month)"
)
CHAMBERBUDGET_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM chamber_energy_budgets b "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM chambers c WHERE c.code = b.chamber_code)"
)
CHAMBERBUDGET_DECOMMISSIONED_SQL = (
    "SELECT COUNT(*) FROM chamber_energy_budgets b "
    "JOIN chambers c ON c.code = b.chamber_code "
    "WHERE b.enabled = 1 AND c.status = 'decommissioned'"
)


def chamberbudget_incoherent_sql(conn: sqlite3.Connection) -> str | None:
    """The incoherent count query, or None when the table is absent."""
    if not _table_exists(conn, "chamber_energy_budgets"):
        return None
    parts = [f"({CHAMBERBUDGET_INCOHERENT_SQL})", f"({CHAMBERBUDGET_TWIN_SQL})"]
    if _table_exists(conn, "chambers"):
        parts.append(f"({CHAMBERBUDGET_ORPHAN_SQL})")
    return "SELECT " + " + ".join(parts)


def ops24_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Chamber energy budget findings."""
    del moment  # no age-based finding; the variance report owns timing
    check = _make_check(conn, add)
    incoherent = chamberbudget_incoherent_sql(conn)
    if incoherent is not None:
        check(
            "error",
            "chamber_energy_budget_incoherent",
            "chamber energy budgets whose ceiling, month, note, or stamps "
            "disagree, duplicate an identity, or name an unknown chamber",
            incoherent,
        )
        if _table_exists(conn, "chambers"):
            check(
                "warning",
                "chamber_energy_budget_decommissioned",
                "enabled chamber energy budgets on decommissioned chambers",
                CHAMBERBUDGET_DECOMMISSIONED_SQL,
            )
