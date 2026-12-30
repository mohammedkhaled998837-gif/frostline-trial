"""Operations checks for the health verdict (ops19-ops25).

One spec table drives the site-hours, holiday-pack, dock-door
blackout, chamber-defrost, calibration-reminder, chamber-energy
budget, and dock-door maintenance checks: each is skipped when
its table is absent, sub-counts are skipped when their table is
absent, and the definitions are shared with ``doctor`` so the
two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops19 import (
    SITE_HOURS_PROFILE_EMPTY_SQL,
    SITE_HOURS_PROFILE_INCOHERENT_SQL,
    SITE_HOURS_PROFILE_ORPHAN_SQL,
    SITE_OPENING_HOURS_INCOHERENT_SQL,
    SITE_OPENING_HOURS_ORPHAN_SQL,
)
from frostline.backup_doctor_ops20 import (
    HOLIDAY_PACK_EMPTY_SQL,
    HOLIDAY_PACK_ENTRY_INCOHERENT_SQL,
    HOLIDAY_PACK_ENTRY_ORPHAN_SQL,
    HOLIDAY_PACK_INCOHERENT_SQL,
)
from frostline.backup_doctor_ops21 import (
    BLACKOUT_INCOHERENT_SQL,
    BLACKOUT_ORPHAN_SQL,
    BLACKOUT_OVERLAP_SQL,
    BLACKOUT_STALE_SQL,
)
from frostline.backup_doctor_ops22 import (
    DEFROST_DECOMMISSIONED_SQL,
    DEFROST_INCOHERENT_SQL,
    DEFROST_ORPHAN_SQL,
    DEFROST_OVERLAP_SQL,
)
from frostline.backup_doctor_ops23 import (
    CALIBREMIND_RETIRED_SQL,
    calibremind_incoherent_sql,
)
from frostline.backup_doctor_ops24 import (
    CHAMBERBUDGET_DECOMMISSIONED_SQL,
    chamberbudget_incoherent_sql,
)
from frostline.backup_doctor_ops25 import (
    DOORMAINT_INCOHERENT_SQL,
    DOORMAINT_ORPHAN_SQL,
    DOORMAINT_OVERLAP_SQL,
    DOORMAINT_STALE_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts

HealthChecks = Callable[..., list[dict[str, Any]]]


@dataclass(frozen=True)
class _CountQuery:
    """One shared count, skipped while any guard table is absent.

    ``sql=None`` reuses the SQL the spec's gate produced, for the
    checks whose coherence query depends on which tables exist.
    """

    sql: str | None
    guards: tuple[str, ...] = ()
    stale: bool = False


@dataclass(frozen=True)
class _Bucket:
    """One reported count, summed from its queries in order."""

    key: str
    queries: tuple[_CountQuery, ...]


@dataclass(frozen=True)
class _HealthSpec:
    """Wording and shared SQL for one operations health check."""

    name: str
    check_name: str
    docstring: str
    detail: str
    buckets: tuple[_Bucket, ...]
    gate_table: str | None = None
    gate_sql: Callable[[sqlite3.Connection], str | None] | None = None


def _bind(spec: _HealthSpec) -> HealthChecks:
    """Bind one spec to the shared operations health shape."""

    def checks(conn: sqlite3.Connection, *, today: str, moment: datetime) -> list[dict[str, Any]]:
        del today  # the stale bounds are moments, not dates
        gate_sql = spec.gate_sql(conn) if spec.gate_sql is not None else None
        if spec.gate_table is not None and not _table_exists(conn, spec.gate_table):
            return []
        if spec.gate_sql is not None and gate_sql is None:
            return []
        counts: dict[str, int] = {}
        for bucket in spec.buckets:
            total = 0
            for query in bucket.queries:
                if not all(_table_exists(conn, table) for table in query.guards):
                    continue
                sql = query.sql if query.sql is not None else gate_sql
                if sql is None:  # unreachable: the gate already refused
                    continue
                params = (format_ts(moment - timedelta(days=365)),) if query.stale else ()
                total += _count(conn, sql, params)
            counts[bucket.key] = total
        return [
            _check(
                spec.check_name,
                "degraded" if any(counts.values()) else "ok",
                spec.detail.format(**counts),
                **counts,
            )
        ]

    checks.__name__ = spec.name
    checks.__qualname__ = spec.name
    checks.__doc__ = spec.docstring
    return checks


def _q(sql: str | None, *guards: str, stale: bool = False) -> _CountQuery:
    return _CountQuery(sql=sql, guards=guards, stale=stale)


ops19_health_checks = _bind(
    _HealthSpec(
        name="ops19_health_checks",
        check_name="site_hours_alerts",
        docstring="Site-hours coherence plus profiles closed all week.",
        detail=(
            "{incoherent_profiles} site hours profile(s) and "
            "{incoherent_windows} opening window(s) disagree, "
            "{empty_profiles} profile(s) closed all week"
        ),
        gate_table="site_hours_profiles",
        buckets=(
            _Bucket(
                "incoherent_profiles",
                (
                    _q(SITE_HOURS_PROFILE_INCOHERENT_SQL),
                    _q(SITE_HOURS_PROFILE_ORPHAN_SQL, "sites"),
                ),
            ),
            _Bucket(
                "incoherent_windows",
                (
                    _q(SITE_OPENING_HOURS_INCOHERENT_SQL, "site_opening_hours"),
                    _q(SITE_OPENING_HOURS_ORPHAN_SQL, "site_opening_hours"),
                ),
            ),
            _Bucket(
                "empty_profiles",
                (_q(SITE_HOURS_PROFILE_EMPTY_SQL, "site_opening_hours"),),
            ),
        ),
    )
)

ops20_health_checks = _bind(
    _HealthSpec(
        name="ops20_health_checks",
        check_name="holiday_packs_alerts",
        docstring="Holiday-pack coherence plus packs with nothing to apply.",
        detail=(
            "{incoherent_packs} holiday pack(s) and "
            "{incoherent_entries} pack entry(ies) disagree, "
            "{empty_packs} pack(s) with no entries"
        ),
        gate_table="holiday_packs",
        buckets=(
            _Bucket("incoherent_packs", (_q(HOLIDAY_PACK_INCOHERENT_SQL),)),
            _Bucket(
                "incoherent_entries",
                (
                    _q(HOLIDAY_PACK_ENTRY_INCOHERENT_SQL, "holiday_pack_entries"),
                    _q(HOLIDAY_PACK_ENTRY_ORPHAN_SQL, "holiday_pack_entries"),
                ),
            ),
            _Bucket(
                "empty_packs",
                (_q(HOLIDAY_PACK_EMPTY_SQL, "holiday_pack_entries"),),
            ),
        ),
    )
)

ops21_health_checks = _bind(
    _HealthSpec(
        name="ops21_health_checks",
        check_name="dock_door_blackouts_alerts",
        docstring="Blackout coherence plus active windows long past their end.",
        detail=(
            "{incoherent_blackouts} dock door blackout(s) disagree, "
            "{stale_blackouts} active blackout(s) ended over a year ago"
        ),
        gate_table="dock_door_blackouts",
        buckets=(
            _Bucket(
                "incoherent_blackouts",
                (
                    _q(BLACKOUT_INCOHERENT_SQL),
                    _q(BLACKOUT_OVERLAP_SQL),
                    _q(BLACKOUT_ORPHAN_SQL, "dock_doors"),
                ),
            ),
            _Bucket("stale_blackouts", (_q(BLACKOUT_STALE_SQL, stale=True),)),
        ),
    )
)

ops22_health_checks = _bind(
    _HealthSpec(
        name="ops22_health_checks",
        check_name="chamber_defrost_schedules_alerts",
        docstring="Defrost coherence plus enabled runs on decommissioned chambers.",
        detail=(
            "{incoherent_schedules} chamber defrost schedule(s) disagree, "
            "{decommissioned_schedules} enabled run(s) on decommissioned chambers"
        ),
        gate_table="chamber_defrost_schedules",
        buckets=(
            _Bucket(
                "incoherent_schedules",
                (
                    _q(DEFROST_INCOHERENT_SQL),
                    _q(DEFROST_OVERLAP_SQL),
                    _q(DEFROST_ORPHAN_SQL, "chambers"),
                ),
            ),
            _Bucket(
                "decommissioned_schedules",
                (_q(DEFROST_DECOMMISSIONED_SQL, "chambers"),),
            ),
        ),
    )
)

ops23_health_checks = _bind(
    _HealthSpec(
        name="ops23_health_checks",
        check_name="calibration_reminders_alerts",
        docstring="Reminder coherence plus assignments on retired sensors.",
        detail=(
            "{incoherent_reminders} calibration reminder row(s) disagree, "
            "{retired_assignments} assignment(s) on retired sensors"
        ),
        gate_sql=calibremind_incoherent_sql,
        buckets=(
            _Bucket("incoherent_reminders", (_q(None),)),
            _Bucket(
                "retired_assignments",
                (
                    _q(
                        CALIBREMIND_RETIRED_SQL,
                        "calibration_reminder_assignments",
                        "sensors",
                    ),
                ),
            ),
        ),
    )
)

ops24_health_checks = _bind(
    _HealthSpec(
        name="ops24_health_checks",
        check_name="chamber_energy_budgets_alerts",
        docstring="Budget coherence plus enabled budgets on decommissioned chambers.",
        detail=(
            "{incoherent_budgets} chamber energy budget row(s) disagree, "
            "{decommissioned_budgets} enabled budget(s) on decommissioned chambers"
        ),
        gate_sql=chamberbudget_incoherent_sql,
        buckets=(
            _Bucket("incoherent_budgets", (_q(None),)),
            _Bucket(
                "decommissioned_budgets",
                (_q(CHAMBERBUDGET_DECOMMISSIONED_SQL, "chambers"),),
            ),
        ),
    )
)

ops25_health_checks = _bind(
    _HealthSpec(
        name="ops25_health_checks",
        check_name="dock_door_maintenance_windows_alerts",
        docstring="Maintenance coherence plus scheduled windows long past their end.",
        detail=(
            "{incoherent_windows} dock door maintenance window(s) disagree, "
            "{stale_windows} scheduled window(s) ended over a year ago"
        ),
        gate_table="dock_door_maintenance_windows",
        buckets=(
            _Bucket(
                "incoherent_windows",
                (
                    _q(DOORMAINT_INCOHERENT_SQL),
                    _q(DOORMAINT_OVERLAP_SQL),
                    _q(DOORMAINT_ORPHAN_SQL, "dock_doors"),
                ),
            ),
            _Bucket("stale_windows", (_q(DOORMAINT_STALE_SQL, stale=True),)),
        ),
    )
)
