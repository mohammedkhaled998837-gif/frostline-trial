"""Visitor and contractor management: who is on site, and may they be.

Company approval and contractor insurance are judged at check-in
inside the write transaction, so a renewal or suspension recorded a
minute earlier is honoured. A visit is pre-registered, checked in
against a numbered badge once the induction is acknowledged, and
checked out on departure; walk-ins take the same path in one step.
The company registry (:mod:`frostline.visitors_companies`) and
pre-registration (:mod:`frostline.visitors_registration`) are
re-exported here; reports live in :mod:`frostline.visitors_reports`.
Every mutation audits in-transaction, and guarded updates stop two
gate operators racing the same visit or badge from both winning.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    require_code,
    status_search_clauses,
    where_clause,
)
from frostline.visitors_common import (
    COMPANY_KINDS,
    COMPANY_STATUSES,
    VISIT_SELECT,
    VISIT_STATUSES,
    _clean_ts,
    _visit_row,
    audit_visit,
)
from frostline.visitors_companies import (
    approve_company,
    get_company,
    list_companies,
    register_company,
    renew_insurance,
    suspend_company,
)
from frostline.visitors_schema import require_visitors_schema

__all__ = [
    "COMPANY_KINDS",
    "COMPANY_STATUSES",
    "VISIT_SELECT",
    "VISIT_STATUSES",
    "acknowledge_induction",
    "approve_company",
    "cancel_visit",
    "check_in",
    "check_out",
    "get_company",
    "get_visit",
    "list_companies",
    "list_visits",
    "mark_no_show",
    "pre_register",
    "register_company",
    "renew_insurance",
    "suspend_company",
    "walk_in",
]


def get_visit(conn: sqlite3.Connection, number: str) -> Record:
    """One visit by number."""
    require_visitors_schema(conn)
    return row_to_dict(_visit_row(conn, number))


def list_visits(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    company_code: str | None = None,
    site_code: str | None = None,
    search: str | None = None,
    limit: int = 100,
) -> list[Record]:
    """Visits, newest expected first, optionally filtered."""
    require_visitors_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=VISIT_STATUSES,
        field="visit status",
        search=search,
        search_columns=("v.number", "v.visitor_name", "v.host"),
        status_column="v.status",
    )
    if company_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(company_code, field="company code"))
    if site_code is not None:
        clauses.append("s.code = ?")
        params.append(require_code(site_code, field="site code"))
    params.append(capped_limit(limit))
    rows = conn.execute(
        VISIT_SELECT + where_clause(clauses) + " ORDER BY v.expected_from DESC, v.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def acknowledge_induction(
    conn: sqlite3.Connection,
    number: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record that the visitor acknowledged the site induction.

    Idempotent: the first acknowledgement stands. A finished visit
    cannot acknowledge after the fact.
    """
    require_visitors_schema(conn)
    ack_at = _clean_ts(at, field="induction at", not_future=True) if at is not None else now_ts()
    with db_module.transaction(conn):
        visit = _visit_row(conn, number)
        if str(visit["induction_ack_at"]):
            return row_to_dict(visit)
        if str(visit["status"]) not in ("expected", "checked_in"):
            raise StateError(
                f"visit {visit['number']} is {visit['status']}; "
                "induction can no longer be acknowledged"
            )
        conn.execute(
            "UPDATE visits SET induction_ack_at = ?, updated_at = ? WHERE id = ?",
            (ack_at, now_ts(), visit["id"]),
        )
        audit_visit(conn, actor, "induction", visit["number"], {"induction_ack_at": ack_at})
        return row_to_dict(_visit_row(conn, str(visit["number"])))


# Pre-registration lives in ``visitors_registration`` (split for
# size); re-exported here so callers see one visitors module. It
# loads before the gate, which imports ``pre_register`` from here.
from frostline.visitors_registration import _insert_visit, pre_register  # noqa: E402,F401,I001

# Gate operations live in ``visitors_gate`` (split for size);
# re-exported here so callers see one visitors module.
from frostline.visitors_gate import (  # noqa: E402
    cancel_visit,
    check_in,
    check_out,
    mark_no_show,
    walk_in,
)
