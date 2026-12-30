"""Visitor companies: the outside organisations allowed on site.

A company starts ``pending``; only an ``approved`` company's people
may check in, and suspending a company stops new check-ins without
erasing its history. Insurance expiry is recorded here and judged
at check-in (see :mod:`frostline.visitors`), so a renewal recorded
late still lets the crew in. Every mutation records an audit entry
inside the same write transaction.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ConflictError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_date,
    require_text,
    status_search_clauses,
    where_clause,
)
from frostline.visitors_common import (
    COMPANY_KINDS,
    COMPANY_SELECT,
    COMPANY_STATUSES,
    _company_row,
    audit_company,
)
from frostline.visitors_schema import require_visitors_schema


def register_company(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    kind: str = "contractor",
    insurance_expiry: str | None = None,
    insurance_reference: str = "",
    contact_name: str = "",
    contact_email: str = "",
    contact_phone: str = "",
    actor: str | None = None,
) -> Record:
    """Register an outside company; it starts pending approval."""
    require_visitors_schema(conn)
    clean_code = require_code(code, field="company code")
    clean_name = require_text(name, field="company name")
    clean_kind = require_choice(kind, COMPANY_KINDS, field="company kind")
    clean_expiry = (
        require_date(insurance_expiry, field="insurance expiry").isoformat()
        if insurance_expiry is not None
        else ""
    )
    clean_reference = optional_text(insurance_reference, field="insurance reference")
    clean_contact = optional_text(contact_name, field="contact name")
    clean_email = optional_email(contact_email, field="contact email")
    clean_phone = optional_text(contact_phone, field="contact phone", max_length=40)
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM visitor_companies WHERE code = ?", (clean_code,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"visitor company code {clean_code} already exists")
        now = now_ts()
        conn.execute(
            "INSERT INTO visitor_companies (code, name, kind, status, insurance_expiry, "
            "insurance_reference, contact_name, contact_email, contact_phone, "
            "created_at, updated_at) VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                clean_kind,
                clean_expiry,
                clean_reference,
                clean_contact,
                clean_email,
                clean_phone,
                now,
                now,
            ),
        )
        audit_company(
            conn,
            actor,
            "register",
            clean_code,
            {"name": clean_name, "kind": clean_kind, "insurance_expiry": clean_expiry},
        )
        return row_to_dict(_company_row(conn, clean_code))


def get_company(conn: sqlite3.Connection, code: str) -> Record:
    """One company by code."""
    require_visitors_schema(conn)
    return row_to_dict(_company_row(conn, code))


def list_companies(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    kind: str | None = None,
    search: str | None = None,
    limit: int = 100,
) -> list[Record]:
    """Companies, optionally filtered by status, kind, or text."""
    require_visitors_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=COMPANY_STATUSES,
        field="company status",
        search=search,
        search_columns=("code", "name"),
    )
    if kind is not None:
        clauses.append("kind = ?")
        params.append(require_choice(kind, COMPANY_KINDS, field="company kind"))
    params.append(capped_limit(limit))
    rows = conn.execute(
        COMPANY_SELECT + where_clause(clauses) + " ORDER BY code LIMIT ?",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def _set_company_status(
    conn: sqlite3.Connection,
    code: str,
    *,
    target: str,
    actor: str | None,
) -> Record:
    require_visitors_schema(conn)
    with db_module.transaction(conn):
        company = _company_row(conn, code)
        if str(company["status"]) == target:
            return row_to_dict(company)
        now = now_ts()
        if target == "approved":
            conn.execute(
                "UPDATE visitor_companies SET status = 'approved', approved_at = ?, "
                "updated_at = ? WHERE id = ?",
                (now, now, company["id"]),
            )
        else:
            conn.execute(
                "UPDATE visitor_companies SET status = 'suspended', updated_at = ? WHERE id = ?",
                (now, company["id"]),
            )
        audit_company(
            conn, actor, target, company["code"], {"from": company["status"], "to": target}
        )
        return row_to_dict(_company_row(conn, str(company["code"])))


def approve_company(conn: sqlite3.Connection, code: str, *, actor: str | None = None) -> Record:
    """Approve a company so its people may check in (idempotent)."""
    return _set_company_status(conn, code, target="approved", actor=actor)


def suspend_company(conn: sqlite3.Connection, code: str, *, actor: str | None = None) -> Record:
    """Suspend a company; new check-ins are refused (idempotent)."""
    return _set_company_status(conn, code, target="suspended", actor=actor)


def renew_insurance(
    conn: sqlite3.Connection,
    code: str,
    *,
    insurance_expiry: str,
    insurance_reference: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record a renewed insurance policy expiry for a company."""
    require_visitors_schema(conn)
    clean_expiry = require_date(insurance_expiry, field="insurance expiry").isoformat()
    clean_reference = (
        None
        if insurance_reference is None
        else optional_text(insurance_reference, field="insurance reference")
    )
    with db_module.transaction(conn):
        company = _company_row(conn, code)
        conn.execute(
            "UPDATE visitor_companies SET insurance_expiry = ?, "
            "insurance_reference = COALESCE(?, insurance_reference), updated_at = ? "
            "WHERE id = ?",
            (clean_expiry, clean_reference, now_ts(), company["id"]),
        )
        audit_company(
            conn,
            actor,
            "insurance",
            company["code"],
            {"from": company["insurance_expiry"], "to": clean_expiry},
        )
        return row_to_dict(_company_row(conn, str(company["code"])))
