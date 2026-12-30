"""Visitor gate operations: check-in and walk-in (split)."""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import require_text
from frostline.visitors import pre_register
from frostline.visitors_common import _clean_ts, _visit_row, audit_visit
from frostline.visitors_schema import require_visitors_schema


def _check_company_gate(conn: sqlite3.Connection, visit: sqlite3.Row, *, on_date: str) -> None:
    """Refuse check-in when the visitor's company may not be on site."""
    if visit["company_id"] is None:
        return
    company = conn.execute(
        "SELECT * FROM visitor_companies WHERE id = ?", (visit["company_id"],)
    ).fetchone()
    if company is None:  # pragma: no cover - foreign key guarantees the row
        raise NotFoundError("visitor company", visit["company_id"])
    if str(company["status"]) != "approved":
        raise StateError(
            f"company {company['code']} is {company['status']}; "
            "its people cannot check in until it is approved"
        )
    expiry = str(company["insurance_expiry"])
    if str(company["kind"]) == "contractor" and not expiry:
        raise StateError(
            f"contractor {company['code']} has no insurance on file; "
            "record the policy expiry before check-in"
        )
    if expiry and expiry < on_date:
        raise StateError(
            f"company {company['code']} insurance expired on {expiry}; renew it before check-in"
        )


def _check_in_row(
    conn: sqlite3.Connection,
    visit: sqlite3.Row,
    *,
    badge_number: str,
    at: str,
    induction: bool,
    actor: str | None,
) -> Record:
    """Check one expected visit in; caller holds the write transaction."""
    if str(visit["status"]) != "expected":
        raise StateError(
            f"visit {visit['number']} is {visit['status']}; only an expected visit can check in"
        )
    ack_at = str(visit["induction_ack_at"]) or (at if induction else "")
    if not ack_at:
        raise StateError(
            f"visit {visit['number']} has not acknowledged the site induction; "
            "acknowledge it first or pass induction at check-in"
        )
    if parse_ts(ack_at) > parse_ts(at):
        raise ValidationError(f"induction acknowledgement {ack_at} is after check-in {at}")
    _check_company_gate(conn, visit, on_date=at[:10])
    badge_holder = conn.execute(
        "SELECT number FROM visits WHERE status = 'checked_in' AND badge_number = ?",
        (badge_number,),
    ).fetchone()
    if badge_holder is not None:
        raise ConflictError(
            f"badge {badge_number} is already held by visit {badge_holder['number']}"
        )
    already_in = conn.execute(
        "SELECT number FROM visits WHERE status = 'checked_in' "
        "AND lower(visitor_name) = lower(?) AND company_id IS ? AND id <> ?",
        (visit["visitor_name"], visit["company_id"], visit["id"]),
    ).fetchone()
    if already_in is not None:
        raise ConflictError(
            f"{visit['visitor_name']} is already on site under visit {already_in['number']}"
        )
    cursor = conn.execute(
        "UPDATE visits SET status = 'checked_in', checked_in_at = ?, badge_number = ?, "
        "induction_ack_at = ?, updated_at = ? WHERE id = ? AND status = 'expected'",
        (at, badge_number, ack_at, now_ts(), visit["id"]),
    )
    if cursor.rowcount != 1:  # pragma: no cover - serialized by BEGIN IMMEDIATE
        raise StateError(f"visit {visit['number']} changed under check-in; retry")
    audit_visit(
        conn,
        actor,
        "check_in",
        visit["number"],
        {"badge_number": badge_number, "checked_in_at": at},
    )
    return row_to_dict(_visit_row(conn, str(visit["number"])))


def check_in(
    conn: sqlite3.Connection,
    number: str,
    *,
    badge_number: str,
    at: str | None = None,
    induction: bool = False,
    actor: str | None = None,
) -> Record:
    """Check an expected visitor in against a numbered badge.

    The induction must already be acknowledged, or acknowledged
    here with ``induction=True``. Company approval and insurance
    are judged on the check-in date.
    """
    require_visitors_schema(conn)
    # Badges are shouted identifiers like codes: one canonical case,
    # so b-1 and B-1 cannot be held by two visitors at once.
    clean_badge = require_text(badge_number, field="badge number", max_length=40).upper()
    checked_at = (
        _clean_ts(at, field="checked in at", not_future=True) if at is not None else now_ts()
    )
    if not isinstance(induction, bool):
        raise ValidationError(f"induction must be true or false, got {induction!r}")
    with db_module.transaction(conn):
        return _check_in_row(
            conn,
            _visit_row(conn, number),
            badge_number=clean_badge,
            at=checked_at,
            induction=induction,
            actor=actor,
        )


def walk_in(
    conn: sqlite3.Connection,
    *,
    visitor_name: str,
    host: str,
    purpose: str,
    badge_number: str,
    company_code: str | None = None,
    site_code: str | None = None,
    expected_until: str | None = None,
    escort_required: bool = False,
    vehicle_plate: str = "",
    at: str | None = None,
    induction: bool = False,
    actor: str | None = None,
) -> Record:
    """Register and check in an unannounced visitor in one step."""
    require_visitors_schema(conn)
    checked_at = (
        _clean_ts(at, field="checked in at", not_future=True) if at is not None else now_ts()
    )
    # One transaction: a walk-in refused at the gate (suspended
    # company, badge taken) leaves no phantom expected visit behind.
    with db_module.transaction(conn):
        visit = pre_register(
            conn,
            visitor_name=visitor_name,
            host=host,
            purpose=purpose,
            company_code=company_code,
            site_code=site_code,
            expected_from=checked_at,
            expected_until=expected_until,
            escort_required=escort_required,
            vehicle_plate=vehicle_plate,
            actor=actor,
        )
        return check_in(
            conn,
            str(visit["number"]),
            badge_number=badge_number,
            at=checked_at,
            induction=induction,
            actor=actor,
        )


# Close-out operations live in ``visitors_gate_close`` (split for
# size); re-exported here so callers see one visitors_gate module.
from frostline.visitors_gate_close import _close_expected as _close_expected  # noqa: E402, PLC0414
from frostline.visitors_gate_close import cancel_visit as cancel_visit  # noqa: E402, PLC0414
from frostline.visitors_gate_close import check_out as check_out  # noqa: E402, PLC0414
from frostline.visitors_gate_close import mark_no_show as mark_no_show  # noqa: E402, PLC0414
