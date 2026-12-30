"""Operations findings for ``doctor`` (saved views).

Split out of :mod:`frostline.backup_doctor_ops15` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a view over an unknown entity, a filter that is
not a JSON object, spacing the service would have collapsed);
warnings mean operations need attention (views nobody has
touched in over a year, whose filters likely name retired
statuses or customers).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
SAVED_VIEW_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM saved_views WHERE "
    "updated_at < created_at "
    "OR name != trim(name) OR name LIKE '%  %' "
    "OR owner != trim(owner) OR owner LIKE '%  %' "
    "OR entity NOT IN ('assets', 'chambers', 'claims', 'contacts', "
    "'customers', 'documents', 'invoices', 'locations', 'lots', "
    "'orders', 'pallets', 'returns', 'suppliers') "
    "OR shared NOT IN (0, 1) OR is_default NOT IN (0, 1) "
    "OR length(filter_json) > 4000 "
    "OR json_valid(filter_json) = 0 "
    "OR json_type(filter_json) != 'object'"
)
# The partial unique index backstops one default per owner and
# entity, but a hand-rebuilt table may lack it; judge anyway.
SAVED_VIEW_DEFAULT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM ("
    "SELECT owner COLLATE NOCASE AS owner_key, entity FROM saved_views "
    "WHERE is_default = 1 GROUP BY owner_key, entity HAVING COUNT(*) > 1)"
)
SAVED_VIEW_STALE_SQL = "SELECT COUNT(*) FROM saved_views WHERE updated_at < ?"


def ops16_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Saved-view findings."""
    check = _make_check(conn, add)
    if not _table_exists(conn, "saved_views"):
        return
    check(
        "error",
        "saved_view_incoherent",
        "saved views whose entity, filter, flags, or stamps disagree",
        f"SELECT ({SAVED_VIEW_INCOHERENT_SQL}) + ({SAVED_VIEW_DEFAULT_INCOHERENT_SQL})",
    )
    check(
        "warning",
        "saved_view_stale",
        "saved views untouched for over a year; filters may be stale",
        SAVED_VIEW_STALE_SQL,
        (format_ts(moment - timedelta(days=365)),),
    )
