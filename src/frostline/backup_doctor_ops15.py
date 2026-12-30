"""Operations findings for ``doctor`` (address book contacts).

Split out of :mod:`frostline.backup_doctor_ops14` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a contact with no reachable channel, channel
positions with gaps, non-canonical emails, phones, or tags);
warnings mean operations need attention (contacts archived for
over a year, whose details are likely stale if they return).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
CONTACT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM contacts c WHERE "
    "c.updated_at < c.created_at "
    "OR c.name != trim(c.name) OR c.name LIKE '%  %' "
    "OR NOT EXISTS (SELECT 1 FROM contact_methods m "
    "WHERE m.contact_id = c.id) "
    "OR EXISTS (SELECT 1 FROM contact_methods m "
    "WHERE m.contact_id = c.id AND ("
    "(m.method_type = 'email' AND (m.value != lower(m.value) "
    "OR m.value NOT LIKE '%_@_%._%' OR m.value LIKE '%,%')) "
    "OR (m.method_type = 'phone' AND ("
    "m.value GLOB '*[^+0-9]*' "
    "OR length(replace(m.value, '+', '')) NOT BETWEEN 7 AND 15 "
    "OR instr(substr(m.value, 2), '+') > 0)))) "
    "OR EXISTS (SELECT 1 FROM contact_tags t "
    "WHERE t.contact_id = c.id AND (t.tag != lower(t.tag) "
    "OR t.tag GLOB '*[^a-z0-9-]*' OR t.tag GLOB '[-]*'))"
)
# Positions must be the contiguous slots the service writes:
# a gap or a duplicate means the primary channel is ambiguous.
CONTACT_POSITION_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM ("
    "SELECT contact_id, method_type FROM contact_methods "
    "GROUP BY contact_id, method_type "
    "HAVING COUNT(*) > 10 OR MIN(position) != 0 "
    "OR MAX(position) != COUNT(*) - 1 "
    "OR COUNT(DISTINCT position) != COUNT(*))"
)
CONTACT_TAG_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM ("
    "SELECT contact_id FROM contact_tags "
    "GROUP BY contact_id HAVING COUNT(*) > 20)"
)
CONTACT_ARCHIVED_STALE_SQL = (
    "SELECT COUNT(*) FROM contacts WHERE status = 'archived' AND updated_at < ?"
)


def ops15_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Address-book contact findings."""
    check = _make_check(conn, add)
    if not _table_exists(conn, "contacts"):
        return
    if _table_exists(conn, "contact_methods") and _table_exists(conn, "contact_tags"):
        check(
            "error",
            "contact_incoherent",
            "contacts whose stamps, channels, positions, or tags disagree",
            f"SELECT ({CONTACT_INCOHERENT_SQL}) "
            f"+ ({CONTACT_POSITION_INCOHERENT_SQL}) "
            f"+ ({CONTACT_TAG_INCOHERENT_SQL})",
        )
    check(
        "warning",
        "contact_archived_stale",
        "contacts archived for over a year; details are likely stale",
        CONTACT_ARCHIVED_STALE_SQL,
        (format_ts(moment - timedelta(days=365)),),
    )
