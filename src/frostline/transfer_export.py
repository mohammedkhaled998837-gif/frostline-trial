"""CSV export definitions: stable, code-based, deterministic.

Exports use operator-facing codes rather than internal ids wherever a
code exists, column order is fixed, and rows are sorted so two exports
of the same data diff cleanly. ``transfer`` re-exports these names;
this module exists so neither half of CSV transfer grows unwieldy.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path
from typing import Any

from frostline import audit
from frostline.errors import ValidationError
from frostline.transfer_export_commercial import (
    COMMERCIAL_EXPORT_QUERIES,
    COMMERCIAL_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops import (
    OPS_EXPORT_QUERIES,
    OPS_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops3 import (
    OPS3_EXPORT_QUERIES,
    OPS3_EXPORT_REQUIRED_TABLES,
    OPS4_EXPORT_QUERIES,
    OPS4_EXPORT_REQUIRED_TABLES,
    OPS5_EXPORT_QUERIES,
    OPS5_EXPORT_REQUIRED_TABLES,
    OPS6_EXPORT_QUERIES,
    OPS6_EXPORT_REQUIRED_TABLES,
    OPS7_EXPORT_QUERIES,
    OPS7_EXPORT_REQUIRED_TABLES,
    OPS8_EXPORT_QUERIES,
    OPS8_EXPORT_REQUIRED_TABLES,
    OPS9_EXPORT_QUERIES,
    OPS9_EXPORT_REQUIRED_TABLES,
    OPS10_EXPORT_QUERIES,
    OPS10_EXPORT_REQUIRED_TABLES,
    OPS11_EXPORT_QUERIES,
    OPS11_EXPORT_REQUIRED_TABLES,
    OPS12_EXPORT_QUERIES,
    OPS12_EXPORT_REQUIRED_TABLES,
    OPS13_EXPORT_QUERIES,
    OPS13_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops14_15 import (
    OPS14_EXPORT_QUERIES,
    OPS14_EXPORT_REQUIRED_TABLES,
    OPS15_EXPORT_QUERIES,
    OPS15_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops16_22 import (
    OPS16_EXPORT_QUERIES,
    OPS16_EXPORT_REQUIRED_TABLES,
    OPS17_EXPORT_QUERIES,
    OPS17_EXPORT_REQUIRED_TABLES,
    OPS18_EXPORT_QUERIES,
    OPS18_EXPORT_REQUIRED_TABLES,
    OPS19_EXPORT_QUERIES,
    OPS19_EXPORT_REQUIRED_TABLES,
    OPS20_EXPORT_QUERIES,
    OPS20_EXPORT_REQUIRED_TABLES,
    OPS21_EXPORT_QUERIES,
    OPS21_EXPORT_REQUIRED_TABLES,
    OPS22_EXPORT_QUERIES,
    OPS22_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops23_29 import (
    OPS23_EXPORT_QUERIES,
    OPS23_EXPORT_REQUIRED_TABLES,
    OPS24_EXPORT_QUERIES,
    OPS24_EXPORT_REQUIRED_TABLES,
    OPS25_EXPORT_QUERIES,
    OPS25_EXPORT_REQUIRED_TABLES,
    OPS26_EXPORT_QUERIES,
    OPS26_EXPORT_REQUIRED_TABLES,
    OPS27_EXPORT_QUERIES,
    OPS27_EXPORT_REQUIRED_TABLES,
    OPS28_EXPORT_QUERIES,
    OPS28_EXPORT_REQUIRED_TABLES,
    OPS29_EXPORT_QUERIES,
    OPS29_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops30_36 import (
    OPS30_EXPORT_QUERIES,
    OPS30_EXPORT_REQUIRED_TABLES,
    OPS31_EXPORT_QUERIES,
    OPS31_EXPORT_REQUIRED_TABLES,
    OPS32_EXPORT_QUERIES,
    OPS32_EXPORT_REQUIRED_TABLES,
    OPS33_EXPORT_QUERIES,
    OPS33_EXPORT_REQUIRED_TABLES,
    OPS34_EXPORT_QUERIES,
    OPS34_EXPORT_REQUIRED_TABLES,
    OPS35_EXPORT_QUERIES,
    OPS35_EXPORT_REQUIRED_TABLES,
    OPS36_EXPORT_QUERIES,
    OPS36_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_ops37_39 import (
    OPS37_EXPORT_QUERIES,
    OPS37_EXPORT_REQUIRED_TABLES,
    OPS38_EXPORT_QUERIES,
    OPS38_EXPORT_REQUIRED_TABLES,
    OPS39_EXPORT_QUERIES,
    OPS39_EXPORT_REQUIRED_TABLES,
)
from frostline.transfer_export_workforce import (
    WORKFORCE_EXPORT_QUERIES,
    WORKFORCE_EXPORT_REQUIRED_TABLES,
    _cols,
)

EXPORT_QUERIES: dict[str, tuple[tuple[str, ...], str]] = {
    "sites": (
        _cols("code name timezone city country status created_at"),
        "SELECT code, name, timezone, city, country, status, created_at FROM sites ORDER BY code",
    ),
    "chambers": (
        _cols(
            "code name kind temp_min_milli temp_max_milli target_milli status site_code created_at"
        ),
        "SELECT ch.code, ch.name, ch.kind, ch.temp_min_milli, ch.temp_max_milli, "
        "ch.target_milli, ch.status, COALESCE(s.code, '') AS site_code, ch.created_at "
        "FROM chambers ch LEFT JOIN sites s ON s.id = ch.site_id ORDER BY ch.code",
    ),
    "locations": (
        _cols("code chamber_code aisle rack level position kind capacity_units status created_at"),
        "SELECT l.code, c.code AS chamber_code, l.aisle, l.rack, l.level, "
        "l.position, l.kind, l.capacity_units, l.status, l.created_at "
        "FROM locations l JOIN chambers c ON c.id = l.chamber_id ORDER BY l.code",
    ),
    "customers": (
        _cols("code name email phone billing_terms_days credit_limit_cents status created_at"),
        "SELECT code, name, email, phone, billing_terms_days, credit_limit_cents, "
        "status, created_at FROM customers ORDER BY code",
    ),
    "products": (
        _cols(
            "customer_code sku name unit temp_class allowed_chamber_kinds "
            "shelf_life_days weight_grams status created_at"
        ),
        "SELECT c.code AS customer_code, p.sku, p.name, p.unit, p.temp_class, "
        "COALESCE(p.allowed_chamber_kinds, '') AS allowed_chamber_kinds, "
        "p.shelf_life_days, p.weight_grams, p.status, p.created_at "
        "FROM products p JOIN customers c ON c.id = p.customer_id "
        "ORDER BY c.code, p.sku",
    ),
    "lots": (
        _cols("customer_code sku lot_code expiry_date received_at status created_at"),
        "SELECT c.code AS customer_code, p.sku, lo.lot_code, lo.expiry_date, "
        "lo.received_at, lo.status, lo.created_at FROM lots lo "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "ORDER BY c.code, p.sku, lo.expiry_date, lo.lot_code",
    ),
    "stock": (
        _cols(
            "customer_code sku lot_code expiry_date location_code chamber_code qty_units "
            "reserved_units available_units updated_at"
        ),
        "SELECT c.code AS customer_code, p.sku, lo.lot_code, lo.expiry_date, "
        "l.code AS location_code, ch.code AS chamber_code, s.qty_units, "
        "s.reserved_units, s.qty_units - s.reserved_units AS available_units, "
        "s.updated_at FROM stock s "
        "JOIN lots lo ON lo.id = s.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN locations l ON l.id = s.location_id "
        "JOIN chambers ch ON ch.id = l.chamber_id "
        "ORDER BY c.code, p.sku, lo.lot_code, l.code",
    ),
    "movements": (
        _cols(
            "id kind customer_code sku lot_code from_location_code to_location_code qty_units "
            "reference actor note created_at"
        ),
        "SELECT m.id, m.kind, c.code AS customer_code, p.sku, lo.lot_code, "
        "fl.code AS from_location_code, tl.code AS to_location_code, m.qty_units, "
        "m.reference, m.actor, m.note, m.created_at FROM movements m "
        "JOIN lots lo ON lo.id = m.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "LEFT JOIN locations fl ON fl.id = m.from_location_id "
        "LEFT JOIN locations tl ON tl.id = m.to_location_id ORDER BY m.id",
    ),
    "orders": (
        _cols(
            "reference customer_code status requested_ship_at shipped_at carrier tracking "
            "priority note created_at"
        ),
        "SELECT o.reference, c.code AS customer_code, o.status, o.requested_ship_at, "
        "o.shipped_at, o.carrier, o.tracking, o.priority, o.note, o.created_at "
        "FROM orders o JOIN customers c ON c.id = o.customer_id ORDER BY o.reference",
    ),
    "invoices": (
        _cols(
            "number customer_code status period_start period_end issued_at due_at subtotal_cents "
            "tax_cents total_cents paid_cents balance_cents created_at"
        ),
        "SELECT i.number, c.code AS customer_code, i.status, i.period_start, "
        "i.period_end, i.issued_at, i.due_at, i.subtotal_cents, i.tax_cents, "
        "i.total_cents, i.paid_cents, i.total_cents - i.paid_cents AS balance_cents, "
        "i.created_at FROM invoices i JOIN customers c ON c.id = i.customer_id "
        "ORDER BY i.number",
    ),
    "equipment": (
        _cols(
            "code name kind chamber_code site_code status manufacturer model serial_number "
            "installed_on warranty_until note created_at"
        ),
        "SELECT e.code, e.name, e.kind, COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(s.code, '') AS site_code, e.status, e.manufacturer, e.model, "
        "e.serial_number, e.installed_on, e.warranty_until, e.note, e.created_at "
        "FROM maintenance_equipment e "
        "LEFT JOIN chambers ch ON ch.id = e.chamber_id "
        "LEFT JOIN sites s ON s.id = e.site_id ORDER BY e.code",
    ),
    "energy_meters": (
        _cols(
            "code name chamber_code site_code status serial_number installed_on retired_on note "
            "created_at"
        ),
        "SELECT m.code, m.name, COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(s.code, '') AS site_code, m.status, m.serial_number, "
        "m.installed_on, m.retired_on, m.note, m.created_at "
        "FROM energy_meters m "
        "LEFT JOIN chambers ch ON ch.id = m.chamber_id "
        "LEFT JOIN sites s ON s.id = m.site_id ORDER BY m.code",
    ),
    "service_levels": (
        _cols(
            "customer_code dispatch_lead_hours otif_target_bp excursion_tolerance_minutes "
            "effective_from note created_at updated_at"
        ),
        "SELECT c.code AS customer_code, s.dispatch_lead_hours, "
        "s.otif_target_bp, s.excursion_tolerance_minutes, s.effective_from, "
        "s.note, s.created_at, s.updated_at "
        "FROM customer_service_levels s "
        "JOIN customers c ON c.id = s.customer_id ORDER BY c.code",
    ),
    "returns": (
        _cols(
            "number customer_code order_reference status reason restock_fee_bp "
            "suggested_credit_cents credit_note_number authorized_at received_at inspected_at "
            "closed_at cancelled_at created_at updated_at"
        ),
        "SELECT r.number, c.code AS customer_code, "
        "COALESCE(o.reference, '') AS order_reference, r.status, r.reason, "
        "r.restock_fee_bp, r.suggested_credit_cents, r.credit_note_number, "
        "r.authorized_at, r.received_at, r.inspected_at, r.closed_at, "
        "r.cancelled_at, r.created_at, r.updated_at "
        "FROM return_authorizations r "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN orders o ON o.id = r.order_id ORDER BY r.number",
    ),
    "pallets": (
        _cols(
            "pallet_type_code kind qty customer_code reference_kind reference_code reason note "
            "actor occurred_at created_at"
        ),
        "SELECT pt.code AS pallet_type_code, m.kind, m.qty, "
        "COALESCE(c.code, '') AS customer_code, m.reference_kind, "
        "m.reference_code, m.reason, m.note, m.actor, m.occurred_at, "
        "m.created_at "
        "FROM pallet_movements m "
        "JOIN pallet_types pt ON pt.id = m.pallet_type_id "
        "LEFT JOIN customers c ON c.id = m.customer_id "
        "ORDER BY pt.code, m.occurred_at, m.id",
    ),
    "tempering_jobs": (
        _cols(
            "number kind chamber_code customer_code status target_core_milli tolerance_milli "
            "planned_minutes rate_cents_per_unit_hour scheduled_start_at scheduled_end_at "
            "started_at finished_at achieved_core_milli charge_cents failure_reason created_by "
            "created_at"
        ),
        "SELECT j.number, j.kind, ch.code AS chamber_code, "
        "cu.code AS customer_code, j.status, j.target_core_milli, "
        "j.tolerance_milli, j.planned_minutes, "
        "j.rate_cents_per_unit_hour, j.scheduled_start_at, "
        "j.scheduled_end_at, j.started_at, j.finished_at, "
        "j.achieved_core_milli, j.charge_cents, j.failure_reason, "
        "j.created_by, j.created_at "
        "FROM tempering_jobs j "
        "JOIN chambers ch ON ch.id = j.chamber_id "
        "JOIN customers cu ON cu.id = j.customer_id ORDER BY j.number",
    ),
    "audit": (
        _cols("id actor action entity entity_id detail created_at"),
        "SELECT id, actor, action, entity, entity_id, detail, created_at "
        "FROM audit_log ORDER BY id",
    ),
}

# Labour, dock, and tempering-billing entities live in
# transfer_export_workforce, claims/waves/recall in
# transfer_export_ops, so no module grows unwieldy.
EXPORT_QUERIES.update(WORKFORCE_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS_EXPORT_QUERIES)
EXPORT_QUERIES.update(COMMERCIAL_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS3_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS4_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS5_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS6_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS7_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS8_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS9_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS10_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS11_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS12_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS13_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS14_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS15_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS16_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS17_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS18_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS19_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS20_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS21_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS22_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS23_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS24_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS25_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS26_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS27_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS28_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS29_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS30_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS31_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS32_EXPORT_QUERIES)
EXPORT_QUERIES.update(OPS33_EXPORT_QUERIES)
EXPORT_QUERIES.update({**OPS34_EXPORT_QUERIES, **OPS35_EXPORT_QUERIES, **OPS36_EXPORT_QUERIES})
EXPORT_QUERIES.update({**OPS37_EXPORT_QUERIES, **OPS38_EXPORT_QUERIES, **OPS39_EXPORT_QUERIES})

EXPORT_ENTITIES = tuple(EXPORT_QUERIES)

# Entities whose tables a pre-domain database may not have yet.
# Exporting one from such a database is a typed error naming the
# missing table, not a raw sqlite failure; core entities predate
# every migration and need no guard.
EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = {
    "sites": ("sites",),
    "equipment": ("maintenance_equipment", "chambers", "sites"),
    "energy_meters": ("energy_meters", "chambers", "sites"),
    "service_levels": ("customer_service_levels", "customers"),
    "returns": ("return_authorizations", "customers", "orders"),
    "pallets": ("pallet_movements", "pallet_types", "customers"),
    "tempering_jobs": ("tempering_jobs", "chambers", "customers"),
    **WORKFORCE_EXPORT_REQUIRED_TABLES,
    **OPS_EXPORT_REQUIRED_TABLES,
    **COMMERCIAL_EXPORT_REQUIRED_TABLES,
    **OPS3_EXPORT_REQUIRED_TABLES,
    **OPS4_EXPORT_REQUIRED_TABLES,
    **OPS5_EXPORT_REQUIRED_TABLES,
    **OPS6_EXPORT_REQUIRED_TABLES,
    **OPS7_EXPORT_REQUIRED_TABLES,
    **OPS8_EXPORT_REQUIRED_TABLES,
    **OPS9_EXPORT_REQUIRED_TABLES,
    **OPS10_EXPORT_REQUIRED_TABLES,
    **OPS11_EXPORT_REQUIRED_TABLES,
    **OPS12_EXPORT_REQUIRED_TABLES,
    **OPS13_EXPORT_REQUIRED_TABLES,
    **OPS14_EXPORT_REQUIRED_TABLES,
    **OPS15_EXPORT_REQUIRED_TABLES,
    **OPS16_EXPORT_REQUIRED_TABLES,
    **OPS17_EXPORT_REQUIRED_TABLES,
    **OPS18_EXPORT_REQUIRED_TABLES,
    **OPS19_EXPORT_REQUIRED_TABLES,
    **OPS20_EXPORT_REQUIRED_TABLES,
    **OPS21_EXPORT_REQUIRED_TABLES,
    **OPS22_EXPORT_REQUIRED_TABLES,
    **OPS23_EXPORT_REQUIRED_TABLES,
    **OPS24_EXPORT_REQUIRED_TABLES,
    **OPS25_EXPORT_REQUIRED_TABLES,
    **OPS26_EXPORT_REQUIRED_TABLES,
    **OPS27_EXPORT_REQUIRED_TABLES,
    **OPS28_EXPORT_REQUIRED_TABLES,
    **OPS29_EXPORT_REQUIRED_TABLES,
    **OPS30_EXPORT_REQUIRED_TABLES,
    **OPS31_EXPORT_REQUIRED_TABLES,
    **OPS32_EXPORT_REQUIRED_TABLES,
    **OPS33_EXPORT_REQUIRED_TABLES,
    **OPS34_EXPORT_REQUIRED_TABLES,
    **OPS35_EXPORT_REQUIRED_TABLES,
    **OPS36_EXPORT_REQUIRED_TABLES,
    **OPS37_EXPORT_REQUIRED_TABLES,
    **OPS38_EXPORT_REQUIRED_TABLES,
    **OPS39_EXPORT_REQUIRED_TABLES,
}


def _require_export_tables(conn: sqlite3.Connection, entity: str) -> None:
    existing = {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    missing = [table for table in EXPORT_REQUIRED_TABLES.get(entity, ()) if table not in existing]
    if missing:
        raise ValidationError(
            f"cannot export {entity}: this database has no "
            f"{', '.join(missing)} table; upgrade Frostline so its "
            "migration runs before exporting"
        )


def _safe_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection in exported text.

    Customer and product names are operator/customer-controlled; a name
    like ``=2+2+cmd|...`` must open as text in a spreadsheet, not run
    as a formula. A leading apostrophe is the conventional escape and
    is stripped again by spreadsheet applications on display.
    """
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_csv(conn: sqlite3.Connection, entity: str) -> str:
    """Render one entity as CSV text with a header row."""
    key = entity.strip().lower()
    if key not in EXPORT_QUERIES:
        raise ValidationError(
            f"cannot export {entity!r}; choose one of: {', '.join(EXPORT_ENTITIES)}"
        )
    _require_export_tables(conn, key)
    columns, query = EXPORT_QUERIES[key]
    if key == "chambers" and not any(
        str(row[1]) == "site_id" for row in conn.execute("PRAGMA table_info(chambers)")
    ):
        # Pre-multi-site database: chambers have no site assignment
        # yet, so the column exports empty instead of crashing.
        query = (
            "SELECT code, name, kind, temp_min_milli, temp_max_milli, "
            "target_milli, status, '' AS site_code, created_at "
            "FROM chambers ORDER BY code"
        )
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in conn.execute(query):
        writer.writerow(["" if row[col] is None else _safe_cell(row[col]) for col in columns])
    return buffer.getvalue()


def export_to_file(
    conn: sqlite3.Connection,
    entity: str,
    path: str | Path,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Write an export to ``path`` and audit that data left the system."""
    text = export_csv(conn, entity)
    target = Path(path).expanduser()
    if target.is_dir():
        raise ValidationError(f"export path is a directory: {target}")
    try:
        if str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    except OSError as exc:
        raise ValidationError(f"cannot write export to {target}: {exc}") from None
    # Count records, not lines: quoted fields may contain newlines.
    row_count = max(len(list(csv.reader(io.StringIO(text)))) - 1, 0)
    with conn:
        audit.record(
            conn,
            actor=actor,
            action="export.csv",
            entity=entity.strip().lower(),
            detail={"path": str(target), "rows": row_count},
        )
    return {"entity": entity.strip().lower(), "path": str(target), "rows": row_count}
