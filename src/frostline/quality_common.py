"""Shared quality/HACCP vocabulary, lookups, and NCR insertion.

Checklists, inspections, nonconformances, and reports all resolve the
same rows and speak the same status/severity language; those mechanics
live here once so the feature modules only carry their own workflow.
Measured values are exact integer milli-units (``-18500`` for -18.5 C,
``250000`` for 250 ppm): no float ever decides pass or fail.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline.db import fetch_all, fetch_one
from frostline.errors import NotFoundError
from frostline.timeutil import now_ts
from frostline.validation import require_code, require_positive_int

__all__ = ["fetch_all", "fetch_one"]

# Site-defined severity vocabulary: the labels a site grades its
# nonconformances with. Frostline stores the chosen label; it does
# not grade severity itself and assumes no default label.
SEVERITIES = ("minor", "major", "critical")
CHECK_TYPES = ("boolean", "numeric")
INSPECTION_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
NCR_STATUSES = ("open", "contained", "closed", "void")
ACTION_STATUSES = ("open", "in_progress", "awaiting_verification", "closed", "cancelled")
MAX_RECURRING_OCCURRENCES = 52
OPEN_NCR_STATUSES = ("open", "contained")
OPEN_ACTION_STATUSES = ("open", "in_progress", "awaiting_verification")

audit_checklist = audit.entity_recorder("quality_checklist", "quality.checklist")
audit_inspection = audit.entity_recorder("quality_inspection", "quality.inspection")
_audit_ncr = audit.entity_recorder("quality_nonconformance", "quality.ncr")


def resolve_checklist(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="checklist code")
    row = fetch_one(conn, "SELECT * FROM quality_checklists WHERE code = ?", (normalized,))
    if row is None:
        raise NotFoundError("checklist", normalized)
    return row


def resolve_chamber(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="chamber code")
    row = fetch_one(conn, "SELECT * FROM chambers WHERE code = ?", (normalized,))
    if row is None:
        raise NotFoundError("chamber", normalized)
    return row


def get_inspection_row(conn: sqlite3.Connection, inspection_id: int) -> sqlite3.Row:
    require_positive_int(inspection_id, field="inspection id")
    row = fetch_one(conn, "SELECT * FROM quality_inspections WHERE id = ?", (inspection_id,))
    if row is None:
        raise NotFoundError("inspection", inspection_id)
    return row


def next_ncr_number(conn: sqlite3.Connection, *, year: int) -> str:
    """Next ``NCR-YYYY-NNNN`` number, reconciled against existing rows."""
    prefix = f"NCR-{year}-"
    row = fetch_one(
        conn,
        "SELECT MAX(CAST(substr(number, ?) AS INTEGER)) AS top "
        "FROM quality_nonconformances WHERE number LIKE ?",
        (len(prefix) + 1, prefix + "%"),
    )
    top = int(row["top"]) if row is not None and row["top"] is not None else 0
    return f"{prefix}{top + 1:04d}"


def insert_nonconformance(
    conn: sqlite3.Connection,
    *,
    source: str,
    severity: str,
    title: str,
    description: str,
    raised_by: str,
    inspection_id: int | None = None,
    result_id: int | None = None,
    chamber_id: int | None = None,
    lot_id: int | None = None,
    excursion_id: int | None = None,
) -> int:
    """Insert one NCR inside the caller's transaction; returns its id."""
    stamp = now_ts()
    number = next_ncr_number(conn, year=int(stamp[:4]))
    cursor = conn.execute(
        "INSERT INTO quality_nonconformances (number, source, inspection_id, result_id, "
        "chamber_id, lot_id, excursion_id, severity, title, description, raised_by, "
        "raised_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            number,
            source,
            inspection_id,
            result_id,
            chamber_id,
            lot_id,
            excursion_id,
            severity,
            title,
            description,
            raised_by,
            stamp,
            stamp,
        ),
    )
    ncr_id = int(cursor.lastrowid or 0)
    _audit_ncr(
        conn,
        raised_by,
        "raise",
        ncr_id,
        {"number": number, "source": source, "severity": severity, "title": title},
    )
    return ncr_id
