"""Operations findings for ``doctor`` (holiday packs).

Split out of :mod:`frostline.backup_doctor_ops19` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a pack or entry shape the service would never have
stored, an entry whose pack is missing); warnings mean
operations need attention (a pack with no entries, which cannot
be applied to any calendar).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: an upper-case pack
# code, spacing-collapsed names, trimmed description, source,
# note, and actors, and a canonical stored date.
HOLIDAY_PACK_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM holiday_packs WHERE "
    "updated_at < created_at "
    "OR code != trim(code) OR length(code) > 64 "
    "OR substr(code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR code GLOB '*[^A-Z0-9._/-]*' "
    "OR name = '' OR name != trim(name) OR length(name) > 120 "
    "OR name GLOB '*  *' "
    "OR description != trim(description) OR length(description) > 500 "
    "OR source != trim(source) OR length(source) > 200 "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
HOLIDAY_PACK_ENTRY_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM holiday_pack_entries WHERE "
    "updated_at < created_at "
    "OR pack_code != trim(pack_code) OR length(pack_code) > 64 "
    "OR substr(pack_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR pack_code GLOB '*[^A-Z0-9._/-]*' "
    "OR holiday_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
    "OR date(holiday_date) IS NULL OR date(holiday_date) != holiday_date "
    "OR name = '' OR name != trim(name) OR length(name) > 120 "
    "OR name GLOB '*  *' "
    "OR typeof(recurring) != 'integer' OR recurring NOT IN (0, 1) "
    "OR note != trim(note) OR length(note) > 500 "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
HOLIDAY_PACK_ENTRY_ORPHAN_SQL = (
    "SELECT COUNT(*) FROM holiday_pack_entries e "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM holiday_packs p WHERE p.code = e.pack_code)"
)
HOLIDAY_PACK_EMPTY_SQL = (
    "SELECT COUNT(*) FROM holiday_packs p "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM holiday_pack_entries e WHERE e.pack_code = p.code)"
)


def ops20_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Holiday-pack findings."""
    del moment  # the checks are shape based, not age based
    check = _make_check(conn, add)
    if _table_exists(conn, "holiday_packs"):
        check(
            "error",
            "holiday_pack_incoherent",
            "holiday packs whose code, wording, or stamps disagree",
            HOLIDAY_PACK_INCOHERENT_SQL,
        )
        if _table_exists(conn, "holiday_pack_entries"):
            check(
                "warning",
                "holiday_pack_empty",
                "holiday packs with no entries, which cannot be applied",
                HOLIDAY_PACK_EMPTY_SQL,
            )
    if _table_exists(conn, "holiday_pack_entries"):
        orphan = (
            f" + ({HOLIDAY_PACK_ENTRY_ORPHAN_SQL})" if _table_exists(conn, "holiday_packs") else ""
        )
        check(
            "error",
            "holiday_pack_entry_incoherent",
            "holiday pack entries whose date, name, or stamps disagree",
            f"SELECT ({HOLIDAY_PACK_ENTRY_INCOHERENT_SQL}){orphan}",
        )
