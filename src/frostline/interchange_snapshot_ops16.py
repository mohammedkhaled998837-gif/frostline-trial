"""Snapshot version 21-44 export queries (contacts through site holds).

Split out of :mod:`frostline.interchange_snapshot_ops9` at the
version seam so no module crosses the size cap. A contact is
named by its name within its kind, the address book's own unique
key; its channels name the contact plus their type and position
(the ordered slot, first of each type being primary), and its
tags name the contact and the label. A saved view is named by
its owner, entity, and name, its own unique key, and carries its
canonical filter JSON verbatim. A unit is named by its code and
carries its exact rational factor; a holiday is named by its
stored date, site code (empty is global), and name. No row
carries an internal id, so the entities restore onto any
database with their migrations (a site holiday's site is named
by code and restored with the sites section). An FX reference
rate is named by its ordered currency pair and date and carries
its exact rate as canonical decimal text. A site hours profile
is named by its site code (restored with the sites section) and
pins the IANA time zone its windows are read in; a window is
named by that site code plus its weekday (0 is Monday) and
carries canonical local ``HH:MM`` open and close times, a close
earlier than the open running overnight. A holiday pack is named
by its code and an entry by that code plus its stored date and
name; packs are definitions kept apart from the live calendar,
so restoring one changes no calendar until it is applied. A dock
door blackout is named by its door code, window, and recording
moment, so a cancelled window and its re-recorded replacement
both restore; the door is named by code and restored with the
dock section when the register exists. A chamber defrost
schedule is named by its chamber code, weekday (0 is Monday),
and UTC start clock, and carries its duration and enabled flag
verbatim, so a parked pattern restores parked; the chamber is
named by code and restored with the chambers section. A
calibration reminder rule is named by its sensor type and
carries its interval, warning window, and enabled flag
verbatim, so a parked rule restores parked; an assignment is
named by its sensor code and names the type that sensor is, so
it restores after both the sensors and the rules. A chamber
energy budget is named by its chamber code and period month
and carries its exact milli-kWh ceiling, alert share, and
enabled flag verbatim, so a parked budget restores parked;
the chamber is named by code and restored with the chambers
section. A dock door maintenance window is named by its door
code, window, and recording moment, so a completed or
cancelled window and its re-planned replacement both restore;
the door is named by code and restored with the dock section
when the register exists. A customer credit hold is named by
its customer code and placing moment, so a released hold and
its replacement both restore; the customer is named by code
and restored with the customers section when the register
exists. A location quarantine hold is named by its location
code and placing moment, so a released hold and its
replacement both restore; the location is named by code and
restored with the locations section when the register exists.
A supplier quality hold is named by its supplier code and
placing moment, so a released hold and its replacement both
restore; the supplier is named by code and restored with the
suppliers section when the register exists. A chamber access
hold is named by its chamber code and placing moment, so a
released hold and its replacement both restore; the chamber
is named by code and restored with the chambers section when
the register exists. A dock door access hold is named by its
door code and placing moment, so a released hold and its
replacement both restore; the door is named by code and
restored with the dock section when the register exists. A
sensor hold is named by its sensor code and placing moment,
so a released hold and its replacement both restore; the
sensor is named by code and restored with the sensors section
when the register exists. A customer hold is named by its
customer code and placing moment, so a released hold and its
replacement both restore; the customer is named by code and
restored with the customers section when the register exists. A
location hold is named by its location code and placing moment, so a
released hold and its replacement both restore; the location is named
by code and restored with the locations section when the register
exists. An asset hold is named by its asset code and placing moment,
so a released hold and its replacement both restore; the asset is
named by code and restored with the fixed-assets section when the
register exists. A vehicle hold is named by its vehicle plate and
placing moment, so a released hold and its replacement both
restore; the vehicle is named by plate and restored with the
yard-vehicles section when the register exists. A pallet hold
is named by its pallet type code and placing moment, so a
released hold and its replacement both restore; the type is
named by code and restored with the pallet-types section when
the register exists. A container hold is named by its container
plate and placing moment, so a released hold and its
replacement both restore; the container is named by plate and
restored with the yard-vehicles section when the register
exists. A site hold is named by its site code and placing
moment, so a released hold and its replacement both restore;
the site is named by code and restored with the sites section
when the register exists.
"""

from __future__ import annotations

OPS16_SNAPSHOT_QUERIES: dict[str, str] = {
    "contacts": (
        "SELECT name, kind, organisation, notes, status, "
        "created_at, created_by, updated_at, updated_by "
        "FROM contacts ORDER BY name COLLATE NOCASE, kind, name"
    ),
    "contact_methods": (
        "SELECT c.name AS contact_name, c.kind AS contact_kind, "
        "m.method_type, m.value, m.position "
        "FROM contact_methods m "
        "JOIN contacts c ON c.id = m.contact_id "
        "ORDER BY c.name COLLATE NOCASE, c.kind, m.method_type, "
        "m.position, m.value"
    ),
    "contact_tags": (
        "SELECT c.name AS contact_name, c.kind AS contact_kind, "
        "t.tag FROM contact_tags t "
        "JOIN contacts c ON c.id = t.contact_id "
        "ORDER BY c.name COLLATE NOCASE, c.kind, t.tag"
    ),
}

OPS16_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "contacts": ("contacts",),
    "contact_methods": ("contact_methods", "contacts"),
    "contact_tags": ("contact_tags", "contacts"),
}

OPS17_SNAPSHOT_QUERIES: dict[str, str] = {
    "saved_views": (
        "SELECT name, entity, filter_json, owner, shared, is_default, "
        "created_at, created_by, updated_at, updated_by "
        "FROM saved_views "
        "ORDER BY owner COLLATE NOCASE, entity, name COLLATE NOCASE, name"
    ),
}

OPS17_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "saved_views": ("saved_views",),
}

OPS18_SNAPSHOT_QUERIES: dict[str, str] = {
    "units_of_measure": (
        "SELECT code, name, dimension, factor_num, factor_den, status, "
        "description, created_at, created_by, updated_at, updated_by, "
        "retired_at, retired_reason FROM units_of_measure "
        "ORDER BY code COLLATE NOCASE, code"
    ),
    "holidays": (
        "SELECT holiday_date, name, site_code, recurring, note, "
        "created_at, created_by, updated_at, updated_by FROM holidays "
        "ORDER BY holiday_date, site_code, name COLLATE NOCASE, name"
    ),
}

OPS18_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "units_of_measure": ("units_of_measure",),
    "holidays": ("holidays",),
}

OPS19_SNAPSHOT_QUERIES: dict[str, str] = {
    "fx_reference_rates": (
        "SELECT base_currency, quote_currency, rate_date, rate_text, "
        "source, note, created_at, created_by, updated_at, updated_by "
        "FROM fx_reference_rates "
        "ORDER BY base_currency, quote_currency, rate_date"
    ),
}

OPS19_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "fx_reference_rates": ("fx_reference_rates",),
}

OPS20_SNAPSHOT_QUERIES: dict[str, str] = {
    "site_hours_profiles": (
        "SELECT site_code, timezone, note, created_at, created_by, "
        "updated_at, updated_by FROM site_hours_profiles "
        "ORDER BY site_code"
    ),
    "site_opening_hours": (
        "SELECT site_code, weekday, opens_at, closes_at, created_at, "
        "created_by, updated_at, updated_by FROM site_opening_hours "
        "ORDER BY site_code, weekday"
    ),
}

OPS20_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "site_hours_profiles": ("site_hours_profiles",),
    "site_opening_hours": ("site_opening_hours", "site_hours_profiles"),
}

OPS21_SNAPSHOT_QUERIES: dict[str, str] = {
    "holiday_packs": (
        "SELECT code, name, description, source, created_at, "
        "created_by, updated_at, updated_by FROM holiday_packs "
        "ORDER BY code COLLATE NOCASE, code"
    ),
    "holiday_pack_entries": (
        "SELECT pack_code, holiday_date, name, recurring, note, "
        "created_at, created_by, updated_at, updated_by "
        "FROM holiday_pack_entries "
        "ORDER BY pack_code COLLATE NOCASE, holiday_date, "
        "name COLLATE NOCASE, name"
    ),
}

OPS21_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "holiday_packs": ("holiday_packs",),
    "holiday_pack_entries": ("holiday_pack_entries", "holiday_packs"),
}

OPS22_SNAPSHOT_QUERIES: dict[str, str] = {
    "dock_door_blackouts": (
        "SELECT door_code, starts_at, ends_at, reason, status, "
        "created_at, created_by, updated_at, updated_by, "
        "cancelled_at, cancelled_by FROM dock_door_blackouts "
        "ORDER BY door_code, starts_at, ends_at, created_at, id"
    ),
}

OPS22_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "dock_door_blackouts": ("dock_door_blackouts",),
}

OPS23_SNAPSHOT_QUERIES: dict[str, str] = {
    "chamber_defrost_schedules": (
        "SELECT chamber_code, weekday, starts_at, duration_minutes, "
        "note, enabled, created_at, created_by, updated_at, updated_by "
        "FROM chamber_defrost_schedules "
        "ORDER BY chamber_code, weekday, starts_at"
    ),
}

OPS23_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "chamber_defrost_schedules": ("chamber_defrost_schedules",),
}

OPS24_SNAPSHOT_QUERIES: dict[str, str] = {
    "calibration_reminder_rules": (
        "SELECT sensor_type, interval_days, warn_before_days, note, "
        "enabled, created_at, created_by, updated_at, updated_by "
        "FROM calibration_reminder_rules ORDER BY sensor_type"
    ),
    "calibration_reminder_assignments": (
        "SELECT sensor_code, sensor_type, created_at, created_by, "
        "updated_at, updated_by FROM calibration_reminder_assignments "
        "ORDER BY sensor_type, sensor_code"
    ),
}

OPS24_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "calibration_reminder_rules": ("calibration_reminder_rules",),
    "calibration_reminder_assignments": (
        "calibration_reminder_assignments",
        "calibration_reminder_rules",
    ),
}

OPS25_SNAPSHOT_QUERIES: dict[str, str] = {
    "chamber_energy_budgets": (
        "SELECT chamber_code, period_month, budget_milli_kwh, "
        "alert_percent, note, enabled, created_at, created_by, "
        "updated_at, updated_by FROM chamber_energy_budgets "
        "ORDER BY period_month, chamber_code"
    ),
}

OPS25_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "chamber_energy_budgets": ("chamber_energy_budgets",),
}

OPS26_SNAPSHOT_QUERIES: dict[str, str] = {
    "dock_door_maintenance_windows": (
        "SELECT door_code, starts_at, ends_at, work, contractor, "
        "work_order, status, created_at, created_by, updated_at, "
        "updated_by, closed_at, closed_by "
        "FROM dock_door_maintenance_windows "
        "ORDER BY door_code, starts_at, ends_at, created_at, id"
    ),
}

OPS26_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "dock_door_maintenance_windows": ("dock_door_maintenance_windows",),
}


OPS27_SNAPSHOT_QUERIES: dict[str, str] = {
    "customer_credit_holds": (
        "SELECT customer_code, reason, note, exposure_cents, status, "
        "created_at, created_by, updated_at, updated_by, released_at, "
        "released_by, release_note FROM customer_credit_holds "
        "ORDER BY customer_code, created_at, id"
    ),
}

OPS27_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "customer_credit_holds": ("customer_credit_holds",),
}

OPS28_SNAPSHOT_QUERIES: dict[str, str] = {
    "location_quarantine_holds": (
        "SELECT location_code, zone_kind, reason, note, review_by, "
        "status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note "
        "FROM location_quarantine_holds "
        "ORDER BY location_code, created_at, id"
    ),
}

OPS28_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "location_quarantine_holds": ("location_quarantine_holds",),
}

OPS29_SNAPSHOT_QUERIES: dict[str, str] = {
    "supplier_quality_holds": (
        "SELECT supplier_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM supplier_quality_holds "
        "ORDER BY supplier_code, created_at, id"
    ),
}

OPS29_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "supplier_quality_holds": ("supplier_quality_holds",),
}

OPS30_SNAPSHOT_QUERIES: dict[str, str] = {
    "chamber_access_holds": (
        "SELECT chamber_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM chamber_access_holds "
        "ORDER BY chamber_code, created_at, id"
    ),
}

OPS30_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "chamber_access_holds": ("chamber_access_holds",),
}

OPS31_SNAPSHOT_QUERIES: dict[str, str] = {
    "dock_door_holds": (
        "SELECT door_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM dock_door_holds "
        "ORDER BY door_code, created_at, id"
    ),
}

OPS31_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "dock_door_holds": ("dock_door_holds",),
}

OPS32_SNAPSHOT_QUERIES: dict[str, str] = {
    "sensor_holds": (
        "SELECT sensor_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM sensor_holds "
        "ORDER BY sensor_code, created_at, id"
    ),
}

OPS32_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "sensor_holds": ("sensor_holds",),
}

OPS33_SNAPSHOT_QUERIES: dict[str, str] = {
    "customer_holds": (
        "SELECT customer_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM customer_holds "
        "ORDER BY customer_code, created_at, id"
    ),
}

OPS33_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "customer_holds": ("customer_holds",),
}

OPS34_SNAPSHOT_QUERIES: dict[str, str] = {
    "location_holds": (
        "SELECT location_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM location_holds "
        "ORDER BY location_code, created_at, id"
    ),
}

OPS34_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "location_holds": ("location_holds",),
}

OPS35_SNAPSHOT_QUERIES: dict[str, str] = {
    "asset_holds": (
        "SELECT asset_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM asset_holds "
        "ORDER BY asset_code, created_at, id"
    ),
}

OPS35_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "asset_holds": ("asset_holds",),
}

OPS36_SNAPSHOT_QUERIES: dict[str, str] = {
    "vehicle_holds": (
        "SELECT vehicle_plate, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM vehicle_holds "
        "ORDER BY vehicle_plate, created_at, id"
    ),
}

OPS36_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "vehicle_holds": ("vehicle_holds",),
}

OPS37_SNAPSHOT_QUERIES: dict[str, str] = {
    "pallet_holds": (
        "SELECT pallet_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM pallet_holds "
        "ORDER BY pallet_code, created_at, id"
    ),
}

OPS37_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "pallet_holds": ("pallet_holds",),
}

OPS38_SNAPSHOT_QUERIES: dict[str, str] = {
    "container_holds": (
        "SELECT container_plate, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM container_holds "
        "ORDER BY container_plate, created_at, id"
    ),
}

OPS38_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "container_holds": ("container_holds",),
}

OPS39_SNAPSHOT_QUERIES: dict[str, str] = {
    "site_holds": (
        "SELECT site_code, category, severity, reason, note, "
        "review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note "
        "FROM site_holds "
        "ORDER BY site_code, created_at, id"
    ),
}

OPS39_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "site_holds": ("site_holds",),
}
