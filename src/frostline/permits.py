"""Permits to work: hazardous work under a signed authorisation.

A permit is drafted with its hazards, controls, and isolation
points as child rows (:mod:`frostline.permits_children`); issuing
it holds the chamber against any overlapping live permit and
requires every control confirmed; the acceptor accepting it
starts the work and requires every isolation applied. Issuing
and accepting live in :mod:`frostline.permits_activation`;
suspension, extension, and the closing handback live in
:mod:`frostline.permits_lifecycle`; both are re-exported here.

Every mutation audits in-transaction and transitions use guarded
updates, so two issuers racing the same chamber window, or two
operators closing the same permit, cannot both win. Reports live
in :mod:`frostline.permits_reports`.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ConflictError, ValidationError
from frostline.numbering import next_document_number
from frostline.permits_children import (
    add_control,
    add_hazard,
    add_isolation,
    apply_isolation,
    confirm_control,
    restore_isolation,
)
from frostline.permits_common import (
    ISOLATION_METHODS,
    LIVE_STATUSES,
    PERMIT_SELECT,
    PERMIT_STATUSES,
    PERMIT_TYPES,
    RISK_LEVELS,
    _audit,
    _collapse_name,
    _event,
    _permit_dict,
    _permit_row,
    _resolve_chamber,
    _resolve_site_id,
    _site_chamber_filter,
    _validity_window,
)
from frostline.permits_lifecycle import (
    cancel_permit,
    close_permit,
    extend_validity,
    resume_permit,
    suspend_permit,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_text,
    status_search_clauses,
    where_clause,
)

__all__ = [
    "ISOLATION_METHODS",
    "LIVE_STATUSES",
    "PERMIT_STATUSES",
    "PERMIT_TYPES",
    "RISK_LEVELS",
    "accept_permit",
    "add_control",
    "add_hazard",
    "add_isolation",
    "apply_isolation",
    "cancel_permit",
    "close_permit",
    "confirm_control",
    "create_permit",
    "extend_validity",
    "get_permit",
    "issue_permit",
    "list_permits",
    "restore_isolation",
    "resume_permit",
    "suspend_permit",
]


def create_permit(
    conn: sqlite3.Connection,
    *,
    permit_type: str,
    work_description: str,
    issuer: str,
    acceptor: str,
    valid_from: str,
    valid_until: str,
    site_code: str | None = None,
    chamber_code: str | None = None,
    location_detail: str = "",
    actor: str | None = None,
) -> Record:
    """Draft a permit; hazards and controls are added before issue."""
    require_permits_schema(conn)
    clean_type = require_choice(permit_type, PERMIT_TYPES, field="permit type")
    clean_work = require_text(work_description, field="work description", max_length=1000)
    clean_issuer = _collapse_name(require_text(issuer, field="issuer", max_length=80))
    clean_acceptor = _collapse_name(require_text(acceptor, field="acceptor", max_length=80))
    if clean_issuer.casefold() == clean_acceptor.casefold():
        raise ValidationError(
            "issuer and acceptor must be different people; nobody issues a permit to themselves"
        )
    clean_detail = optional_text(location_detail, field="location detail", max_length=200)
    window_from, window_until = _validity_window(valid_from, valid_until)
    with db_module.transaction(conn):
        site_id = _resolve_site_id(conn, site_code)
        chamber_id, chamber_site_id = _resolve_chamber(conn, chamber_code)
        if site_id is None and chamber_id is None:
            raise ValidationError("a permit needs a site, a chamber, or both")
        if site_id is not None and chamber_site_id is not None and site_id != chamber_site_id:
            raise ConflictError(
                f"chamber {require_code(chamber_code or '', field='chamber code')} belongs to "
                "a different site than the one named"
            )
        number = next_document_number(conn, prefix="PTW", table="permits")
        now = now_ts()
        cursor = conn.execute(
            "INSERT INTO permits (number, permit_type, site_id, chamber_id, location_detail, "
            "work_description, issuer, acceptor, status, valid_from, valid_until, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)",
            (
                number,
                clean_type,
                site_id if site_id is not None else chamber_site_id,
                chamber_id,
                clean_detail,
                clean_work,
                clean_issuer,
                clean_acceptor,
                window_from,
                window_until,
                now,
                now,
            ),
        )
        _event(conn, int(cursor.lastrowid or 0), kind="created", at=now, actor_name=clean_issuer)
        _audit(
            conn,
            actor,
            "permit.create",
            number,
            {"permit_type": clean_type, "valid_from": window_from},
        )
        return _permit_dict(conn, _permit_row(conn, number), children=True)


def get_permit(conn: sqlite3.Connection, number: str) -> Record:
    """One permit with its hazards, controls, isolations, and events."""
    require_permits_schema(conn)
    return _permit_dict(conn, _permit_row(conn, number), children=True)


def list_permits(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    permit_type: str | None = None,
    site_code: str | None = None,
    chamber_code: str | None = None,
    search: str | None = None,
    limit: int = 100,
) -> list[Record]:
    """Permits, soonest validity first, optionally filtered."""
    require_permits_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=PERMIT_STATUSES,
        field="permit status",
        search=search,
        search_columns=("p.number", "p.work_description", "p.issuer", "p.acceptor"),
        status_column="p.status",
    )
    if permit_type is not None:
        clauses.append("p.permit_type = ?")
        params.append(require_choice(permit_type, PERMIT_TYPES, field="permit type"))
    _site_chamber_filter(clauses, params, site_code, chamber_code)
    params.append(capped_limit(limit))
    rows = conn.execute(
        PERMIT_SELECT + where_clause(clauses) + " ORDER BY p.valid_from, p.id LIMIT ?",
        params,
    ).fetchall()
    return [_permit_dict(conn, row) for row in rows]


# Issuing and accepting are implemented in permits_activation and
# re-exported here so callers see one module.
from frostline.permits_activation import accept_permit, issue_permit  # noqa: E402
