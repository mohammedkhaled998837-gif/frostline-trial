"""Operations findings for ``doctor`` (calibration reminders).

Split out of :mod:`frostline.backup_doctor_ops22` at the version
seam: every check is skipped when its table is absent, so older
databases still get a report. Errors mean the data itself is
inconsistent (a rule or assignment shape the service would never
have stored, a case-fold twin identity, an assignment naming a
rule or sensor that does not exist, or half the schema present
without the other); warnings mean operations need attention (an
assignment recorded against a retired sensor, so the pattern
reads as live when the due list will always leave it off).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention. The
# shapes mirror what the service stores: upper-case codes, a
# 1-3650 day interval, a 0-365 day warning window never
# exceeding the interval, a trimmed note, and a 0/1 flag.
CALIBREMIND_RULE_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_rules WHERE "
    "sensor_type != trim(sensor_type) OR length(sensor_type) > 64 "
    "OR substr(sensor_type, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR sensor_type GLOB '*[^A-Z0-9._/-]*' "
    "OR typeof(interval_days) != 'integer' "
    "OR interval_days NOT BETWEEN 1 AND 3650 "
    "OR typeof(warn_before_days) != 'integer' "
    "OR warn_before_days NOT BETWEEN 0 AND 365 "
    "OR warn_before_days > interval_days "
    "OR note != trim(note) OR length(note) > 200 "
    "OR typeof(enabled) != 'integer' OR enabled NOT IN (0, 1) "
    "OR updated_at < created_at "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
CALIBREMIND_ASSIGNMENT_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_assignments WHERE "
    "sensor_code != trim(sensor_code) OR length(sensor_code) > 64 "
    "OR substr(sensor_code, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR sensor_code GLOB '*[^A-Z0-9._/-]*' "
    "OR sensor_type != trim(sensor_type) OR length(sensor_type) > 64 "
    "OR substr(sensor_type, 1, 1) NOT GLOB '[A-Z0-9]' "
    "OR sensor_type GLOB '*[^A-Z0-9._/-]*' "
    "OR updated_at < created_at "
    "OR created_by = '' OR created_by != trim(created_by) "
    "OR length(created_by) > 80 "
    "OR updated_by = '' OR updated_by != trim(updated_by) "
    "OR length(updated_by) > 80"
)
# The unique indexes are case-sensitive, so a hand edit can park
# a case-fold twin beside the canonical identity; the service
# refuses those as duplicate identity rows.
CALIBREMIND_RULE_TWIN_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_rules a WHERE EXISTS ("
    "SELECT 1 FROM calibration_reminder_rules b "
    "WHERE b.id != a.id AND upper(b.sensor_type) = upper(a.sensor_type))"
)
CALIBREMIND_ASSIGNMENT_TWIN_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_assignments a WHERE EXISTS ("
    "SELECT 1 FROM calibration_reminder_assignments b "
    "WHERE b.id != a.id AND upper(b.sensor_code) = upper(a.sensor_code))"
)
CALIBREMIND_ORPHAN_RULE_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_assignments a "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM calibration_reminder_rules r "
    "WHERE upper(r.sensor_type) = upper(a.sensor_type))"
)
CALIBREMIND_ORPHAN_SENSOR_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_assignments a "
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM sensors s WHERE upper(s.code) = upper(a.sensor_code))"
)
CALIBREMIND_RETIRED_SQL = (
    "SELECT COUNT(*) FROM calibration_reminder_assignments a "
    "JOIN sensors s ON upper(s.code) = upper(a.sensor_code) "
    "WHERE s.status = 'retired'"
)


def calibremind_incoherent_sql(conn: sqlite3.Connection) -> str | None:
    """The incoherent count query, or None when neither table exists.

    Half the schema without the other counts as one incoherence:
    the migration creates both tables together.
    """
    rules = _table_exists(conn, "calibration_reminder_rules")
    assignments = _table_exists(conn, "calibration_reminder_assignments")
    if not rules and not assignments:
        return None
    parts = ["0" if rules and assignments else "1"]
    if rules:
        parts += [f"({CALIBREMIND_RULE_INCOHERENT_SQL})", f"({CALIBREMIND_RULE_TWIN_SQL})"]
    if assignments:
        parts += [
            f"({CALIBREMIND_ASSIGNMENT_INCOHERENT_SQL})",
            f"({CALIBREMIND_ASSIGNMENT_TWIN_SQL})",
        ]
        if rules:
            parts.append(f"({CALIBREMIND_ORPHAN_RULE_SQL})")
        if _table_exists(conn, "sensors"):
            parts.append(f"({CALIBREMIND_ORPHAN_SENSOR_SQL})")
    return "SELECT " + " + ".join(parts)


def ops23_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Calibration reminder rule and assignment findings."""
    del moment  # no age-based finding; the due list owns timing
    check = _make_check(conn, add)
    incoherent = calibremind_incoherent_sql(conn)
    if incoherent is not None:
        check(
            "error",
            "calibration_reminder_incoherent",
            "calibration reminder rules or assignments whose shape or stamps "
            "disagree, duplicate an identity, or name an unknown rule or sensor",
            incoherent,
        )
        if _table_exists(conn, "calibration_reminder_assignments") and _table_exists(
            conn, "sensors"
        ):
            check(
                "warning",
                "calibration_reminder_assignment_retired",
                "calibration reminder assignments on retired sensors",
                CALIBREMIND_RETIRED_SQL,
            )
