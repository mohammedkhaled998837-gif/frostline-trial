"""Hold-register checks for the health verdict.

One spec table drives every register whose health shape is the
same: coherence counts from the shared ``doctor`` definitions,
plus active holds left standing on a register row that has
closed, retired, or decommissioned. Each check is skipped when
its hold table is absent, and the orphan/stranded counts are
skipped when the register table is absent, so health on an
older database reports the schema gap instead of crashing.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_holds import (
    ASSETHOLD_DISPOSED_SQL,
    ASSETHOLD_INCOHERENT_SQL,
    ASSETHOLD_ORPHAN_SQL,
    ASSETHOLD_TWO_ACTIVE_SQL,
    CHAMBERHOLD_DECOMMISSIONED_SQL,
    CHAMBERHOLD_INCOHERENT_SQL,
    CHAMBERHOLD_ORPHAN_SQL,
    CHAMBERHOLD_TWO_ACTIVE_SQL,
    CONTAINERHOLD_INCOHERENT_SQL,
    CONTAINERHOLD_ORPHAN_SQL,
    CONTAINERHOLD_RETIRED_SQL,
    CONTAINERHOLD_TWO_ACTIVE_SQL,
    CREDITHOLD_CLOSED_SQL,
    CREDITHOLD_INCOHERENT_SQL,
    CREDITHOLD_ORPHAN_SQL,
    CREDITHOLD_TWO_ACTIVE_SQL,
    CUSTOMERHOLD_CLOSED_SQL,
    CUSTOMERHOLD_INCOHERENT_SQL,
    CUSTOMERHOLD_ORPHAN_SQL,
    CUSTOMERHOLD_TWO_ACTIVE_SQL,
    DOORHOLD_INCOHERENT_SQL,
    DOORHOLD_ORPHAN_SQL,
    DOORHOLD_RETIRED_SQL,
    DOORHOLD_TWO_ACTIVE_SQL,
    LOCATIONHOLD_DECOMMISSIONED_SQL,
    LOCATIONHOLD_INCOHERENT_SQL,
    LOCATIONHOLD_ORPHAN_SQL,
    LOCATIONHOLD_TWO_ACTIVE_SQL,
    PALLETHOLD_INCOHERENT_SQL,
    PALLETHOLD_ORPHAN_SQL,
    PALLETHOLD_RETIRED_SQL,
    PALLETHOLD_TWO_ACTIVE_SQL,
    QUARANTINE_DECOMMISSIONED_SQL,
    QUARANTINE_INCOHERENT_SQL,
    QUARANTINE_ORPHAN_SQL,
    QUARANTINE_TWO_ACTIVE_SQL,
    SENSORHOLD_INCOHERENT_SQL,
    SENSORHOLD_ORPHAN_SQL,
    SENSORHOLD_RETIRED_SQL,
    SENSORHOLD_TWO_ACTIVE_SQL,
    SITEHOLD_CLOSED_SQL,
    SITEHOLD_INCOHERENT_SQL,
    SITEHOLD_ORPHAN_SQL,
    SITEHOLD_TWO_ACTIVE_SQL,
    SUPPLIERHOLD_CLOSED_SQL,
    SUPPLIERHOLD_INCOHERENT_SQL,
    SUPPLIERHOLD_ORPHAN_SQL,
    SUPPLIERHOLD_TWO_ACTIVE_SQL,
    VEHICLEHOLD_INCOHERENT_SQL,
    VEHICLEHOLD_ORPHAN_SQL,
    VEHICLEHOLD_RETIRED_SQL,
    VEHICLEHOLD_TWO_ACTIVE_SQL,
)
from frostline.observability_health_ops4 import _check

HealthChecks = Callable[..., list[dict[str, Any]]]


@dataclass(frozen=True)
class _HoldHealthSpec:
    """Wording and shared SQL for one register's health check."""

    table: str
    register_table: str
    incoherent_sql: str
    two_active_sql: str
    orphan_sql: str
    stranded_sql: str
    check_name: str
    label: str
    stranded_phrase: str
    stranded_key: str
    docstring: str


def _hold_health_checks(spec: _HoldHealthSpec) -> HealthChecks:
    """Bind one register's spec to the shared health shape."""

    def checks(conn: sqlite3.Connection, *, today: str, moment: datetime) -> list[dict[str, Any]]:
        del today, moment  # the checks are shapes, not ages
        found: list[dict[str, Any]] = []
        if _table_exists(conn, spec.table):
            incoherent = _count(conn, spec.incoherent_sql)
            incoherent += _count(conn, spec.two_active_sql)
            stranded = 0
            if _table_exists(conn, spec.register_table):
                incoherent += _count(conn, spec.orphan_sql)
                stranded = _count(conn, spec.stranded_sql)
            found.append(
                _check(
                    spec.check_name,
                    "degraded" if incoherent or stranded else "ok",
                    f"{incoherent} {spec.label}(s) disagree, "
                    f"{stranded} active hold(s) sit on {spec.stranded_phrase}",
                    incoherent_holds=incoherent,
                    **{spec.stranded_key: stranded},
                )
            )
        return found

    checks.__doc__ = spec.docstring
    return checks


ops26_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="customer_credit_holds",
        register_table="customers",
        incoherent_sql=CREDITHOLD_INCOHERENT_SQL,
        two_active_sql=CREDITHOLD_TWO_ACTIVE_SQL,
        orphan_sql=CREDITHOLD_ORPHAN_SQL,
        stranded_sql=CREDITHOLD_CLOSED_SQL,
        check_name="customer_credit_holds_alerts",
        label="customer credit hold",
        stranded_phrase="closed customers",
        stranded_key="closed_customer_holds",
        docstring="Hold coherence plus active holds left on closed customers.",
    )
)
ops26_health_checks.__name__ = "ops26_health_checks"
ops26_health_checks.__qualname__ = "ops26_health_checks"

ops27_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="location_quarantine_holds",
        register_table="locations",
        incoherent_sql=QUARANTINE_INCOHERENT_SQL,
        two_active_sql=QUARANTINE_TWO_ACTIVE_SQL,
        orphan_sql=QUARANTINE_ORPHAN_SQL,
        stranded_sql=QUARANTINE_DECOMMISSIONED_SQL,
        check_name="location_quarantine_holds_alerts",
        label="location quarantine hold",
        stranded_phrase="decommissioned locations",
        stranded_key="decommissioned_location_holds",
        docstring="Hold coherence plus active holds left on decommissioned locations.",
    )
)
ops27_health_checks.__name__ = "ops27_health_checks"
ops27_health_checks.__qualname__ = "ops27_health_checks"

ops28_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="supplier_quality_holds",
        register_table="suppliers",
        incoherent_sql=SUPPLIERHOLD_INCOHERENT_SQL,
        two_active_sql=SUPPLIERHOLD_TWO_ACTIVE_SQL,
        orphan_sql=SUPPLIERHOLD_ORPHAN_SQL,
        stranded_sql=SUPPLIERHOLD_CLOSED_SQL,
        check_name="supplier_quality_holds_alerts",
        label="supplier quality hold",
        stranded_phrase="closed suppliers",
        stranded_key="closed_supplier_holds",
        docstring="Hold coherence plus active holds left on closed suppliers.",
    )
)
ops28_health_checks.__name__ = "ops28_health_checks"
ops28_health_checks.__qualname__ = "ops28_health_checks"

ops29_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="chamber_access_holds",
        register_table="chambers",
        incoherent_sql=CHAMBERHOLD_INCOHERENT_SQL,
        two_active_sql=CHAMBERHOLD_TWO_ACTIVE_SQL,
        orphan_sql=CHAMBERHOLD_ORPHAN_SQL,
        stranded_sql=CHAMBERHOLD_DECOMMISSIONED_SQL,
        check_name="chamber_access_holds_alerts",
        label="chamber access hold",
        stranded_phrase="decommissioned chambers",
        stranded_key="decommissioned_chamber_holds",
        docstring="Hold coherence plus active holds left on decommissioned chambers.",
    )
)
ops29_health_checks.__name__ = "ops29_health_checks"
ops29_health_checks.__qualname__ = "ops29_health_checks"

ops30_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="dock_door_holds",
        register_table="dock_doors",
        incoherent_sql=DOORHOLD_INCOHERENT_SQL,
        two_active_sql=DOORHOLD_TWO_ACTIVE_SQL,
        orphan_sql=DOORHOLD_ORPHAN_SQL,
        stranded_sql=DOORHOLD_RETIRED_SQL,
        check_name="dock_door_holds_alerts",
        label="dock door access hold",
        stranded_phrase="retired doors",
        stranded_key="retired_door_holds",
        docstring="Hold coherence plus active holds left on retired doors.",
    )
)
ops30_health_checks.__name__ = "ops30_health_checks"
ops30_health_checks.__qualname__ = "ops30_health_checks"

ops31_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="sensor_holds",
        register_table="sensors",
        incoherent_sql=SENSORHOLD_INCOHERENT_SQL,
        two_active_sql=SENSORHOLD_TWO_ACTIVE_SQL,
        orphan_sql=SENSORHOLD_ORPHAN_SQL,
        stranded_sql=SENSORHOLD_RETIRED_SQL,
        check_name="sensor_holds_alerts",
        label="sensor hold",
        stranded_phrase="retired sensors",
        stranded_key="retired_sensor_holds",
        docstring="Hold coherence plus active holds left on retired sensors.",
    )
)
ops31_health_checks.__name__ = "ops31_health_checks"
ops31_health_checks.__qualname__ = "ops31_health_checks"

ops32_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="customer_holds",
        register_table="customers",
        incoherent_sql=CUSTOMERHOLD_INCOHERENT_SQL,
        two_active_sql=CUSTOMERHOLD_TWO_ACTIVE_SQL,
        orphan_sql=CUSTOMERHOLD_ORPHAN_SQL,
        stranded_sql=CUSTOMERHOLD_CLOSED_SQL,
        check_name="customer_holds_alerts",
        label="customer hold",
        stranded_phrase="closed customers",
        stranded_key="closed_customer_holds",
        docstring="Hold coherence plus active holds left on closed customers.",
    )
)
ops32_health_checks.__name__ = "ops32_health_checks"
ops32_health_checks.__qualname__ = "ops32_health_checks"

ops33_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="location_holds",
        register_table="locations",
        incoherent_sql=LOCATIONHOLD_INCOHERENT_SQL,
        two_active_sql=LOCATIONHOLD_TWO_ACTIVE_SQL,
        orphan_sql=LOCATIONHOLD_ORPHAN_SQL,
        stranded_sql=LOCATIONHOLD_DECOMMISSIONED_SQL,
        check_name="location_holds_alerts",
        label="location hold",
        stranded_phrase="decommissioned locations",
        stranded_key="decommissioned_location_holds",
        docstring="Hold coherence plus active holds left on decommissioned locations.",
    )
)
ops33_health_checks.__name__ = "ops33_health_checks"
ops33_health_checks.__qualname__ = "ops33_health_checks"

ops34_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="asset_holds",
        register_table="fixed_assets",
        incoherent_sql=ASSETHOLD_INCOHERENT_SQL,
        two_active_sql=ASSETHOLD_TWO_ACTIVE_SQL,
        orphan_sql=ASSETHOLD_ORPHAN_SQL,
        stranded_sql=ASSETHOLD_DISPOSED_SQL,
        check_name="asset_holds_alerts",
        label="asset hold",
        stranded_phrase="disposed assets",
        stranded_key="disposed_asset_holds",
        docstring="Hold coherence plus active holds left on disposed assets.",
    )
)
ops34_health_checks.__name__ = "ops34_health_checks"
ops34_health_checks.__qualname__ = "ops34_health_checks"

ops35_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="vehicle_holds",
        register_table="yard_vehicles",
        incoherent_sql=VEHICLEHOLD_INCOHERENT_SQL,
        two_active_sql=VEHICLEHOLD_TWO_ACTIVE_SQL,
        orphan_sql=VEHICLEHOLD_ORPHAN_SQL,
        stranded_sql=VEHICLEHOLD_RETIRED_SQL,
        check_name="vehicle_holds_alerts",
        label="vehicle hold",
        stranded_phrase="retired vehicles",
        stranded_key="retired_vehicle_holds",
        docstring="Hold coherence plus active holds left on retired vehicles.",
    )
)
ops35_health_checks.__name__ = "ops35_health_checks"
ops35_health_checks.__qualname__ = "ops35_health_checks"

ops36_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="pallet_holds",
        register_table="pallet_types",
        incoherent_sql=PALLETHOLD_INCOHERENT_SQL,
        two_active_sql=PALLETHOLD_TWO_ACTIVE_SQL,
        orphan_sql=PALLETHOLD_ORPHAN_SQL,
        stranded_sql=PALLETHOLD_RETIRED_SQL,
        check_name="pallet_holds_alerts",
        label="pallet hold",
        stranded_phrase="retired pallet types",
        stranded_key="retired_type_holds",
        docstring="Hold coherence plus active holds left on retired pallet types.",
    )
)
ops36_health_checks.__name__ = "ops36_health_checks"
ops36_health_checks.__qualname__ = "ops36_health_checks"

ops37_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="container_holds",
        register_table="yard_vehicles",
        incoherent_sql=CONTAINERHOLD_INCOHERENT_SQL,
        two_active_sql=CONTAINERHOLD_TWO_ACTIVE_SQL,
        orphan_sql=CONTAINERHOLD_ORPHAN_SQL,
        stranded_sql=CONTAINERHOLD_RETIRED_SQL,
        check_name="container_holds_alerts",
        label="container hold",
        stranded_phrase="retired containers",
        stranded_key="retired_container_holds",
        docstring="Hold coherence plus active holds left on retired containers.",
    )
)
ops37_health_checks.__name__ = "ops37_health_checks"
ops37_health_checks.__qualname__ = "ops37_health_checks"

ops38_health_checks = _hold_health_checks(
    _HoldHealthSpec(
        table="site_holds",
        register_table="sites",
        incoherent_sql=SITEHOLD_INCOHERENT_SQL,
        two_active_sql=SITEHOLD_TWO_ACTIVE_SQL,
        orphan_sql=SITEHOLD_ORPHAN_SQL,
        stranded_sql=SITEHOLD_CLOSED_SQL,
        check_name="site_holds_alerts",
        label="site hold",
        stranded_phrase="closed sites",
        stranded_key="closed_site_holds",
        docstring="Hold coherence plus active holds left on closed sites.",
    )
)
ops38_health_checks.__name__ = "ops38_health_checks"
ops38_health_checks.__qualname__ = "ops38_health_checks"
