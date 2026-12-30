"""Hold-register findings for ``doctor`` (ops26-ops38).

One spec table drives every register whose doctor shape is the
same: customer credit, location quarantine, supplier quality,
chamber access, dock door, sensor, customer, location, asset,
vehicle, pallet, container, and site holds. Every
check is skipped when its table is absent, so older databases
still get a report. Errors mean the data itself is inconsistent
(a hold shape the service would never have stored, two active
holds on one register entry, an entry the register does not
know); warnings mean operations need attention (an active hold
left standing on a closed, retired, or decommissioned entry).

The SQL constants are shared with observability_health so doctor
and the health verdict can never disagree about what needs
attention. The shapes mirror what the services store: an
upper-case register code, known category/severity or zone kind
where the register has them, spacing-collapsed reason and
notes, a canonical review date where present, and release
stamps agreeing with the status and with the last update.
Vehicle and container holds key by yard plate rather than code
(and the container orphan judgement must read the equipment
kind), so those two registers spell their orphan and warning
shapes as spec overrides instead of reusing the code-keyed
builders. Site holds ride snapshot v44, and doctor is where a
standing fence stays visible between restores.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import (
    _hold_incoherent_sql,
    _hold_orphan_sql,
    _hold_register_findings,
    _hold_register_warning_sql,
    _hold_two_active_sql,
)

_REVIEW_DATE = (
    "OR review_by != '' AND review_by NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
)
_SEVERITY = "OR severity NOT IN ('minor', 'major', 'critical') "

Findings = Callable[..., None]


@dataclass(frozen=True)
class _HoldDoctorSpec:
    """Wording and shared SQL for one register's doctor findings."""

    table: str
    code_column: str
    register_table: str
    register_alias: str
    warning_status: str
    error_name: str
    error_message: str
    warning_name: str
    warning_message: str
    docstring: str
    before_reason: str = ""
    after_note: str = _REVIEW_DATE
    orphan_sql_override: str = ""
    warning_sql_override: str = ""

    @property
    def incoherent_sql(self) -> str:
        return _hold_incoherent_sql(
            self.table,
            self.code_column,
            before_reason=self.before_reason,
            after_note=self.after_note,
        )

    @property
    def two_active_sql(self) -> str:
        return _hold_two_active_sql(self.table, self.code_column)

    @property
    def orphan_sql(self) -> str:
        if self.orphan_sql_override:
            return self.orphan_sql_override
        return _hold_orphan_sql(
            self.table, self.code_column, self.register_table, self.register_alias
        )

    @property
    def warning_sql(self) -> str:
        if self.warning_sql_override:
            return self.warning_sql_override
        return _hold_register_warning_sql(
            self.table,
            self.code_column,
            self.register_table,
            self.register_alias,
            self.warning_status,
        )


_CREDIT = _HoldDoctorSpec(
    table="customer_credit_holds",
    code_column="customer_code",
    register_table="customers",
    register_alias="c",
    warning_status="closed",
    error_name="customer_credit_hold_incoherent",
    error_message=(
        "customer credit holds whose reason, exposure, or stamps "
        "disagree, a second active hold on one customer, or an "
        "unknown customer"
    ),
    warning_name="customer_credit_hold_closed_customer",
    warning_message="active customer credit holds on closed customers",
    docstring="Customer credit hold findings.",
    after_note="OR typeof(exposure_cents) != 'integer' OR exposure_cents < 0 ",
)
_QUARANTINE = _HoldDoctorSpec(
    table="location_quarantine_holds",
    code_column="location_code",
    register_table="locations",
    register_alias="l",
    warning_status="decommissioned",
    error_name="location_quarantine_hold_incoherent",
    error_message=(
        "location quarantine holds whose kind, reason, or stamps "
        "disagree, a second active hold on one location, or an "
        "unknown location"
    ),
    warning_name="location_quarantine_hold_decommissioned_location",
    warning_message="active location quarantine holds on decommissioned locations",
    docstring="Location quarantine hold findings.",
    before_reason="OR zone_kind NOT IN ('quality', 'pest', 'temperature', 'damage', 'other') ",
)
_SUPPLIER = _HoldDoctorSpec(
    table="supplier_quality_holds",
    code_column="supplier_code",
    register_table="suppliers",
    register_alias="s",
    warning_status="closed",
    error_name="supplier_quality_hold_incoherent",
    error_message=(
        "supplier quality holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one supplier, "
        "or an unknown supplier"
    ),
    warning_name="supplier_quality_hold_closed_supplier",
    warning_message="active supplier quality holds on closed suppliers",
    docstring="Supplier quality hold findings.",
    before_reason=(
        "OR category NOT IN ('quality', 'contamination', 'temperature', "
        "'documentation', 'audit', 'other') " + _SEVERITY
    ),
)
_CHAMBER = _HoldDoctorSpec(
    table="chamber_access_holds",
    code_column="chamber_code",
    register_table="chambers",
    register_alias="c",
    warning_status="decommissioned",
    error_name="chamber_access_hold_incoherent",
    error_message=(
        "chamber access holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one chamber, "
        "or an unknown chamber"
    ),
    warning_name="chamber_access_hold_decommissioned_chamber",
    warning_message="active chamber access holds on decommissioned chambers",
    docstring="Chamber access hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'contamination', "
        "'security', 'calibration', 'other') " + _SEVERITY
    ),
)
_DOOR = _HoldDoctorSpec(
    table="dock_door_holds",
    code_column="door_code",
    register_table="dock_doors",
    register_alias="d",
    warning_status="retired",
    error_name="dock_door_hold_incoherent",
    error_message=(
        "dock door access holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one door, "
        "or an unknown door"
    ),
    warning_name="dock_door_hold_retired_door",
    warning_message="active dock door access holds on retired doors",
    docstring="Dock door access hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'damage', "
        "'security', 'contamination', 'other') " + _SEVERITY
    ),
)
_SENSOR = _HoldDoctorSpec(
    table="sensor_holds",
    code_column="sensor_code",
    register_table="sensors",
    register_alias="s",
    warning_status="retired",
    error_name="sensor_hold_incoherent",
    error_message=(
        "sensor holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one sensor, "
        "or an unknown sensor"
    ),
    warning_name="sensor_hold_retired_sensor",
    warning_message="active sensor holds on retired sensors",
    docstring="Sensor hold findings.",
    before_reason=(
        "OR category NOT IN ('calibration', 'drift', 'damage', "
        "'communication', 'power', 'other') " + _SEVERITY
    ),
)
_CUSTOMER = _HoldDoctorSpec(
    table="customer_holds",
    code_column="customer_code",
    register_table="customers",
    register_alias="c",
    warning_status="closed",
    error_name="customer_hold_incoherent",
    error_message=(
        "customer holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one customer, "
        "or an unknown customer"
    ),
    warning_name="customer_hold_closed_customer",
    warning_message="active customer holds on closed customers",
    docstring="Customer hold findings.",
    before_reason=(
        "OR category NOT IN ('compliance', 'documentation', 'dispute', "
        "'quality', 'safety', 'other') " + _SEVERITY
    ),
)
_LOCATION = _HoldDoctorSpec(
    table="location_holds",
    code_column="location_code",
    register_table="locations",
    register_alias="l",
    warning_status="decommissioned",
    error_name="location_hold_incoherent",
    error_message=(
        "location holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one location, "
        "or an unknown location"
    ),
    warning_name="location_hold_decommissioned_location",
    warning_message="active location holds on decommissioned locations",
    docstring="Location hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'structural', "
        "'security', 'contamination', 'other') " + _SEVERITY
    ),
)
_ASSET = _HoldDoctorSpec(
    table="asset_holds",
    code_column="asset_code",
    register_table="fixed_assets",
    register_alias="a",
    warning_status="disposed",
    error_name="asset_hold_incoherent",
    error_message=(
        "asset holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one asset, "
        "or an unknown asset"
    ),
    warning_name="asset_hold_disposed_asset",
    warning_message="active asset holds on disposed assets",
    docstring="Asset hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'damage', "
        "'security', 'inspection', 'other') " + _SEVERITY
    ),
)
_VEHICLE = _HoldDoctorSpec(
    table="vehicle_holds",
    code_column="vehicle_plate",
    register_table="yard_vehicles",
    register_alias="v",
    warning_status="retired",
    error_name="vehicle_hold_incoherent",
    error_message=(
        "vehicle holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one vehicle, "
        "or an unknown vehicle"
    ),
    warning_name="vehicle_hold_retired_vehicle",
    warning_message="active vehicle holds on retired vehicles",
    docstring="Vehicle hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'damage', "
        "'documentation', 'inspection', 'other') " + _SEVERITY
    ),
    orphan_sql_override=(
        "SELECT COUNT(*) FROM vehicle_holds h "
        "WHERE NOT EXISTS ("
        "SELECT 1 FROM yard_vehicles v "
        "WHERE v.plate = h.vehicle_plate)"
    ),
    warning_sql_override=(
        "SELECT COUNT(*) FROM vehicle_holds h "
        "JOIN yard_vehicles v "
        "ON v.plate = h.vehicle_plate "
        "WHERE h.status = 'active' AND v.status = 'retired'"
    ),
)
_PALLET = _HoldDoctorSpec(
    table="pallet_holds",
    code_column="pallet_code",
    register_table="pallet_types",
    register_alias="p",
    warning_status="retired",
    error_name="pallet_hold_incoherent",
    error_message=(
        "pallet holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one pallet type, "
        "or an unknown pallet type"
    ),
    warning_name="pallet_hold_retired_type",
    warning_message="active pallet holds on retired pallet types",
    docstring="Pallet hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'damage', 'contamination', "
        "'inspection', 'documentation', 'other') " + _SEVERITY
    ),
)
_CONTAINER = _HoldDoctorSpec(
    table="container_holds",
    code_column="container_plate",
    register_table="yard_vehicles",
    register_alias="v",
    warning_status="retired",
    error_name="container_hold_incoherent",
    error_message=(
        "container holds whose category, severity, reason, "
        "or stamps disagree, a second active hold on one container, "
        "or an unknown container"
    ),
    warning_name="container_hold_retired_container",
    warning_message="active container holds on retired containers",
    docstring="Container hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'damage', 'contamination', "
        "'customs', 'inspection', 'documentation', 'other') " + _SEVERITY
    ),
    orphan_sql_override=(
        "SELECT COUNT(*) FROM container_holds h "
        "WHERE NOT EXISTS ("
        "SELECT 1 FROM yard_vehicles v "
        "WHERE v.plate = h.container_plate "
        "AND v.kind IN ('container', 'reefer_container'))"
    ),
    warning_sql_override=(
        "SELECT COUNT(*) FROM container_holds h "
        "JOIN yard_vehicles v "
        "ON v.plate = h.container_plate "
        "AND v.kind IN ('container', 'reefer_container') "
        "WHERE h.status = 'active' AND v.status = 'retired'"
    ),
)
_SITE = _HoldDoctorSpec(
    table="site_holds",
    code_column="site_code",
    register_table="sites",
    register_alias="s",
    warning_status="closed",
    error_name="site_hold_incoherent",
    error_message=(
        "site holds whose category, severity, reason, or stamps "
        "disagree, a second active hold on one site, or an "
        "unknown site"
    ),
    warning_name="site_hold_closed_site",
    warning_message="active site holds on closed sites",
    docstring="Site hold findings.",
    before_reason=(
        "OR category NOT IN ('safety', 'maintenance', 'contamination', "
        "'security', 'regulatory', 'other') " + _SEVERITY
    ),
)

CREDITHOLD_INCOHERENT_SQL = _CREDIT.incoherent_sql
CREDITHOLD_TWO_ACTIVE_SQL = _CREDIT.two_active_sql
CREDITHOLD_ORPHAN_SQL = _CREDIT.orphan_sql
CREDITHOLD_CLOSED_SQL = _CREDIT.warning_sql
QUARANTINE_INCOHERENT_SQL = _QUARANTINE.incoherent_sql
QUARANTINE_TWO_ACTIVE_SQL = _QUARANTINE.two_active_sql
QUARANTINE_ORPHAN_SQL = _QUARANTINE.orphan_sql
QUARANTINE_DECOMMISSIONED_SQL = _QUARANTINE.warning_sql
SUPPLIERHOLD_INCOHERENT_SQL = _SUPPLIER.incoherent_sql
SUPPLIERHOLD_TWO_ACTIVE_SQL = _SUPPLIER.two_active_sql
SUPPLIERHOLD_ORPHAN_SQL = _SUPPLIER.orphan_sql
SUPPLIERHOLD_CLOSED_SQL = _SUPPLIER.warning_sql
CHAMBERHOLD_INCOHERENT_SQL = _CHAMBER.incoherent_sql
CHAMBERHOLD_TWO_ACTIVE_SQL = _CHAMBER.two_active_sql
CHAMBERHOLD_ORPHAN_SQL = _CHAMBER.orphan_sql
CHAMBERHOLD_DECOMMISSIONED_SQL = _CHAMBER.warning_sql
DOORHOLD_INCOHERENT_SQL = _DOOR.incoherent_sql
DOORHOLD_TWO_ACTIVE_SQL = _DOOR.two_active_sql
DOORHOLD_ORPHAN_SQL = _DOOR.orphan_sql
DOORHOLD_RETIRED_SQL = _DOOR.warning_sql
SENSORHOLD_INCOHERENT_SQL = _SENSOR.incoherent_sql
SENSORHOLD_TWO_ACTIVE_SQL = _SENSOR.two_active_sql
SENSORHOLD_ORPHAN_SQL = _SENSOR.orphan_sql
SENSORHOLD_RETIRED_SQL = _SENSOR.warning_sql
CUSTOMERHOLD_INCOHERENT_SQL = _CUSTOMER.incoherent_sql
CUSTOMERHOLD_TWO_ACTIVE_SQL = _CUSTOMER.two_active_sql
CUSTOMERHOLD_ORPHAN_SQL = _CUSTOMER.orphan_sql
CUSTOMERHOLD_CLOSED_SQL = _CUSTOMER.warning_sql
LOCATIONHOLD_INCOHERENT_SQL = _LOCATION.incoherent_sql
LOCATIONHOLD_TWO_ACTIVE_SQL = _LOCATION.two_active_sql
LOCATIONHOLD_ORPHAN_SQL = _LOCATION.orphan_sql
LOCATIONHOLD_DECOMMISSIONED_SQL = _LOCATION.warning_sql
ASSETHOLD_INCOHERENT_SQL = _ASSET.incoherent_sql
ASSETHOLD_TWO_ACTIVE_SQL = _ASSET.two_active_sql
ASSETHOLD_ORPHAN_SQL = _ASSET.orphan_sql
ASSETHOLD_DISPOSED_SQL = _ASSET.warning_sql
VEHICLEHOLD_INCOHERENT_SQL = _VEHICLE.incoherent_sql
VEHICLEHOLD_TWO_ACTIVE_SQL = _VEHICLE.two_active_sql
VEHICLEHOLD_ORPHAN_SQL = _VEHICLE.orphan_sql
VEHICLEHOLD_RETIRED_SQL = _VEHICLE.warning_sql
PALLETHOLD_INCOHERENT_SQL = _PALLET.incoherent_sql
PALLETHOLD_TWO_ACTIVE_SQL = _PALLET.two_active_sql
PALLETHOLD_ORPHAN_SQL = _PALLET.orphan_sql
PALLETHOLD_RETIRED_SQL = _PALLET.warning_sql
CONTAINERHOLD_INCOHERENT_SQL = _CONTAINER.incoherent_sql
CONTAINERHOLD_TWO_ACTIVE_SQL = _CONTAINER.two_active_sql
CONTAINERHOLD_ORPHAN_SQL = _CONTAINER.orphan_sql
CONTAINERHOLD_RETIRED_SQL = _CONTAINER.warning_sql
SITEHOLD_INCOHERENT_SQL = _SITE.incoherent_sql
SITEHOLD_TWO_ACTIVE_SQL = _SITE.two_active_sql
SITEHOLD_ORPHAN_SQL = _SITE.orphan_sql
SITEHOLD_CLOSED_SQL = _SITE.warning_sql


def _hold_findings(name: str, spec: _HoldDoctorSpec) -> Findings:
    """Bind one register's findings entry point from its spec."""

    def findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
        del moment  # the checks are shapes, not ages
        _hold_register_findings(
            conn,
            add,
            table=spec.table,
            register_table=spec.register_table,
            incoherent_sql=spec.incoherent_sql,
            two_active_sql=spec.two_active_sql,
            orphan_sql=spec.orphan_sql,
            warning_sql=spec.warning_sql,
            error_name=spec.error_name,
            error_message=spec.error_message,
            warning_name=spec.warning_name,
            warning_message=spec.warning_message,
        )

    findings.__name__ = name
    findings.__qualname__ = name
    findings.__doc__ = spec.docstring
    return findings


ops26_findings = _hold_findings("ops26_findings", _CREDIT)
ops27_findings = _hold_findings("ops27_findings", _QUARANTINE)
ops28_findings = _hold_findings("ops28_findings", _SUPPLIER)
ops29_findings = _hold_findings("ops29_findings", _CHAMBER)
ops30_findings = _hold_findings("ops30_findings", _DOOR)
ops31_findings = _hold_findings("ops31_findings", _SENSOR)
ops32_findings = _hold_findings("ops32_findings", _CUSTOMER)
ops33_findings = _hold_findings("ops33_findings", _LOCATION)
ops34_findings = _hold_findings("ops34_findings", _ASSET)
ops35_findings = _hold_findings("ops35_findings", _VEHICLE)
ops36_findings = _hold_findings("ops36_findings", _PALLET)
ops37_findings = _hold_findings("ops37_findings", _CONTAINER)
ops38_findings = _hold_findings("ops38_findings", _SITE)
