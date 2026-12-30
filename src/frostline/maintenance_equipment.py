"""Equipment registry for the maintenance unit.

Split from :mod:`frostline.maintenance`, which re-exports these names.
Equipment optionally ties to a chamber and site; the shared audit
recorders and chamber/site link wrappers used by the sibling
maintenance modules live here with the registry they serve."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.maintenance_schema import require_maintenance_schema
from frostline.render import row_to_dict
from frostline.sites_common import linked_id as _linked_id
from frostline.timeutil import now_ts, parse_date, today_utc
from frostline.validation import optional_date as optional_date  # noqa: PLC0414
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
    require_text,
)

Connection = sqlite3.Connection
Record = dict[str, Any]

__all__ = [
    "EQUIPMENT_KINDS",
    "EQUIPMENT_STATUSES",
    "_linked_id",
    "chamber_id_for",
    "create_equipment",
    "equipment_dict",
    "equipment_row",
    "get_equipment",
    "list_equipment",
    "optional_date",
    "set_equipment_status",
    "site_id_for",
]

EQUIPMENT_KINDS = ("compressor", "evaporator", "door", "forklift", "generator", "sensor", "other")
EQUIPMENT_STATUSES = ("active", "maintenance", "out_of_service", "retired")

_EQUIPMENT_SELECT = (
    "SELECT e.*, c.code AS chamber_code, s.code AS site_code, (SELECT COUNT(*) FROM "
    "maintenance_work_orders w WHERE w.equipment_id = e.id AND w.status IN "
    "('open', 'in_progress')) AS open_work_orders, (SELECT MIN(next_due_on) FROM "
    "maintenance_plans p WHERE p.equipment_id = e.id AND p.status = 'active') AS "
    "next_plan_due_on FROM maintenance_equipment e "
    "LEFT JOIN chambers c ON c.id = e.chamber_id LEFT JOIN sites s ON s.id = e.site_id "
)


_audit_equipment = audit.entity_recorder("equipment", "equipment")
_audit_plan = audit.entity_recorder("maintenance_plan", "plan")
_audit_work = audit.entity_recorder("work_order", "work")
_audit_downtime = audit.entity_recorder("downtime", "downtime")


def chamber_id_for(conn: Connection, code: str | None) -> int | None:
    return _linked_id(conn, code, "chambers", "chamber", "decommissioned")


def site_id_for(conn: Connection, code: str | None) -> int | None:
    return _linked_id(conn, code, "sites", "site", "closed")


def equipment_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch an enriched equipment row by code or raise NotFoundError."""
    normalized = require_code(code, field="equipment code")
    row = conn.execute(_EQUIPMENT_SELECT + "WHERE e.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("equipment", normalized)
    return row  # type: ignore[no-any-return]


def equipment_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    warranty = str(row["warranty_until"])
    record["under_warranty"] = parse_date(warranty) >= today_utc() if warranty else None
    return record


def create_equipment(
    conn: Connection,
    *,
    code: str,
    name: str,
    kind: str,
    chamber_code: str | None = None,
    site_code: str | None = None,
    manufacturer: str = "",
    model: str = "",
    serial_number: str = "",
    installed_on: str | None = None,
    warranty_until: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Register one asset; codes are unique across the whole estate."""
    require_maintenance_schema(conn)
    normalized = require_code(code, field="equipment code")
    clean_name = require_text(name, field="equipment name")
    clean_kind = require_choice(kind, EQUIPMENT_KINDS, field="equipment kind")
    installed = optional_date(installed_on, field="installed on")
    warranty = optional_date(warranty_until, field="warranty until")
    if installed and warranty and warranty < installed:
        raise ValidationError("warranty until must not be before the installed date")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM maintenance_equipment WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"equipment code {normalized} already exists")
        chamber_id = chamber_id_for(conn, chamber_code)  # dead-link check in txn
        site_id = site_id_for(conn, site_code)
        cursor = conn.execute(
            "INSERT INTO maintenance_equipment (code, name, kind, chamber_id, site_id, status, "
            "manufacturer, model, serial_number, installed_on, warranty_until, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
            (
                normalized,
                clean_name,
                clean_kind,
                chamber_id,
                site_id,
                optional_text(manufacturer, field="manufacturer", max_length=100),
                optional_text(model, field="model", max_length=100),
                optional_text(serial_number, field="serial number", max_length=100),
                installed,
                warranty,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        detail = {"code": normalized, "kind": clean_kind}
        _audit_equipment(conn, actor, "create", int(cursor.lastrowid or 0), detail)
    return get_equipment(conn, normalized)


def get_equipment(conn: Connection, code: str) -> Record:
    require_maintenance_schema(conn)
    return equipment_dict(equipment_row(conn, code))


def list_equipment(
    conn: Connection,
    *,
    kind: str | None = None,
    status: str | None = None,
    chamber_code: str | None = None,
    site_code: str | None = None,
    limit: int = 100,
) -> list[Record]:
    require_maintenance_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if kind is not None:
        clauses.append("e.kind = ?")
        params.append(require_choice(kind, EQUIPMENT_KINDS, field="equipment kind"))
    if status is not None:
        clauses.append("e.status = ?")
        params.append(require_choice(status, EQUIPMENT_STATUSES, field="equipment status"))
    if chamber_code is not None:  # filters resolve dead links too
        clauses.append("e.chamber_id = ?")
        params.append(_linked_id(conn, chamber_code, "chambers", "chamber", None))
    if site_code is not None:
        clauses.append("e.site_id = ?")
        params.append(_linked_id(conn, site_code, "sites", "site", None))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(
        _EQUIPMENT_SELECT + where + "ORDER BY e.code LIMIT ?",
        [*params, require_positive_int(limit, field="limit")],
    ).fetchall()
    return [equipment_dict(row) for row in rows]


def set_equipment_status(
    conn: Connection, code: str, *, status: str, actor: str | None = None
) -> Record:
    """Move an asset's status; retired is terminal and refused while
    work orders are open or plans active, so nothing is stranded."""
    require_maintenance_schema(conn)
    new_status = require_choice(status, EQUIPMENT_STATUSES, field="equipment status")
    with db_module.transaction(conn):
        row = equipment_row(conn, code)  # fresh state, not a stale snapshot
        if row["status"] == "retired" and new_status != "retired":
            raise StateError(f"equipment {row['code']} is retired and cannot return to service")
        if new_status == row["status"]:
            return equipment_dict(row)
        if new_status == "retired":
            blockers = conn.execute(
                "SELECT (SELECT COUNT(*) FROM maintenance_work_orders WHERE equipment_id = ? "
                "AND status IN ('open', 'in_progress')) AS orders, "
                "(SELECT COUNT(*) FROM maintenance_plans WHERE equipment_id = ? "
                "AND status = 'active') AS plans",
                (row["id"], row["id"]),
            ).fetchone()
            if blockers is not None and (int(blockers["orders"]) or int(blockers["plans"])):
                raise StateError(
                    f"equipment {row['code']} has {blockers['orders']} open work order(s) "
                    f"and {blockers['plans']} active plan(s); close them before retiring"
                )
        conn.execute(
            "UPDATE maintenance_equipment SET status = ? WHERE id = ?", (new_status, row["id"])
        )
        detail = {"from": str(row["status"]), "to": new_status}
        _audit_equipment(conn, actor, "status", int(row["id"]), detail)
    return get_equipment(conn, str(row["code"]))
