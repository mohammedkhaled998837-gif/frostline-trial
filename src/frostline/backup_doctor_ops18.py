"""Operations findings for ``doctor`` (FX reference rates).

Split out of :mod:`frostline.backup_doctor_ops17` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a pair that is not two distinct ISO codes, a
non-canonical date, a rate that is not canonical decimal text, a
source or note the service would never have stored); warnings
mean operations need attention (a pair whose newest published
rate is over a year old, so nearest-prior lookup silently answers
from stale evidence).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The rate
# checks mirror the canonical decimal text the service stores:
# digits with at most one dot, no sign or exponent, no leading or
# trailing zeros, greater than zero, at most 10^12, and at most
# twelve decimal places.
FX_RATE_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM fx_reference_rates WHERE "
    "updated_at < created_at "
    "OR base_currency NOT GLOB '[A-Z][A-Z][A-Z]' "
    "OR quote_currency NOT GLOB '[A-Z][A-Z][A-Z]' "
    "OR base_currency = quote_currency "
    "OR date(rate_date) IS NULL "
    "OR date(rate_date) <> rate_date "
    "OR rate_text GLOB '*[^0-9.]*' "
    "OR rate_text LIKE '%.%.%' "
    "OR substr(rate_text, 1, 1) = '.' "
    "OR substr(rate_text, -1) = '.' "
    "OR CAST(rate_text AS REAL) <= 0 "
    "OR CAST(rate_text AS REAL) > 1000000000000 "
    "OR (length(rate_text) > 1 AND substr(rate_text, 1, 1) = '0' "
    "AND substr(rate_text, 2, 1) <> '.') "
    "OR rate_text LIKE '%.%0' "
    "OR (instr(rate_text, '.') > 0 "
    "AND length(rate_text) - instr(rate_text, '.') > 12) "
    "OR (instr(rate_text, '.') = 0 AND length(rate_text) > 13) "
    "OR (instr(rate_text, '.') > 14) "
    "OR source != trim(source) OR source LIKE '%  %' "
    "OR length(source) > 120 "
    "OR note != trim(note) OR length(note) > 500 "
    "OR created_by != trim(created_by) OR length(created_by) > 80 "
    "OR updated_by != trim(updated_by) OR length(updated_by) > 80"
)
FX_RATE_STALE_SQL = (
    "SELECT COUNT(*) FROM ("
    "SELECT MAX(rate_date) AS latest FROM fx_reference_rates "
    "GROUP BY base_currency, quote_currency"
    ") WHERE latest < ?"
)


def ops18_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """FX reference-rate findings."""
    check = _make_check(conn, add)
    if _table_exists(conn, "fx_reference_rates"):
        check(
            "error",
            "fx_reference_rate_incoherent",
            "fx reference rates whose pair, date, rate, or stamps disagree",
            FX_RATE_INCOHERENT_SQL,
        )
        check(
            "warning",
            "fx_reference_rate_stale",
            "currency pairs whose newest reference rate is over a year old",
            FX_RATE_STALE_SQL,
            ((moment - timedelta(days=365)).date().isoformat(),),
        )
