"""Visitor handlers for snapshot import (format version 13).

Companies are keyed by code and visits by number. A checked-out,
cancelled, or no-show visit is terminal: an identical re-import
converges and any rewrite is refused. Lifecycle stamps must tell
the same story as the status, induction never follows check-in,
check-out never precedes it, and the gate invariants the service
enforces live -- one holder per badge, one on-site visit per
person and company -- are re-judged for visits this import
created. Company approval and insurance are current state, not
history, so a past check-in is not re-judged against today's
company record: the company may have been suspended, or its
policy renewed, since the visitor walked in.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_id,
    _existing_row,
    _flag,
    _opt_date,
    _optional_code,
    _resolve_code_optional,
    _stamped_upsert,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_text,
)
from frostline.visitors_common import COMPANY_KINDS, COMPANY_STATUSES, VISIT_STATUSES

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_visitor_companies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "kind",
        "status",
        "insurance_expiry",
        "insurance_reference",
        "contact_name",
        "contact_email",
        "contact_phone",
        "approved_at",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="company code")
        status = require_choice(
            _text(row, "status", default="pending"), COMPANY_STATUSES, field="status"
        )
        approved_raw = _text(row, "approved_at")
        approved_at = _timestamp(row, "approved_at") if approved_raw else ""
        if status == "approved" and not approved_at:
            raise ValidationError(f"company {code} is approved but has no approved_at")
        if status == "pending" and approved_at:
            raise ValidationError(f"company {code} is pending but carries an approved_at")
        values = (
            require_text(_text(row, "name"), field="company name"),
            require_choice(_text(row, "kind", default="contractor"), COMPANY_KINDS, field="kind"),
            status,
            _opt_date(row, "insurance_expiry"),
            optional_text(_text(row, "insurance_reference"), field="insurance reference"),
            optional_text(_text(row, "contact_name"), field="contact name"),
            optional_email(_text(row, "contact_email"), field="contact email"),
            optional_text(_text(row, "contact_phone"), field="contact phone", max_length=40),
            approved_at,
        )
        existing_row = _existing_row(imp.conn, "visitor_companies", "code", code)
        _stamped_upsert(
            imp,
            "visitor_companies",
            code,
            _existing_id(existing_row),
            row=row,
            table="visitor_companies",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            prefix_values=(code,),
            before_update=lambda: _company_history(code, existing_row, fields, values, row),
        )

    imp._each("visitor_companies", rows, handle)


def _company_history(
    code: str,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    row: dict[str, Any],
) -> None:
    """Approval is history: an approved company never un-approves.

    Suspending and re-approving are ordinary moves, but the first
    approval stamp stands and a company that was ever approved
    cannot return to pending through a snapshot.
    """
    if existing_row is None:
        return
    was = str(existing_row["status"])
    now = str(values[2])
    if was != "pending" and now == "pending":
        raise ValidationError(
            f"company {code} is {was}; snapshot import cannot return it to pending"
        )
    if str(existing_row["approved_at"]) and values[8] != str(existing_row["approved_at"]):
        raise ValidationError(
            f"company {code} approval stamp is recorded history; snapshot import cannot rewrite it"
        )


def import_visits(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "visitor_name",
        "company_id",
        "site_id",
        "host",
        "purpose",
        "status",
        "expected_from",
        "expected_until",
        "checked_in_at",
        "checked_out_at",
        "badge_number",
        "induction_ack_at",
        "escort_required",
        "vehicle_plate",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="visit number")
        status = require_choice(
            _text(row, "status", default="expected"), VISIT_STATUSES, field="status"
        )
        expected_from = _timestamp(row, "expected_from")
        expected_until = _timestamp(row, "expected_until")
        if expected_until <= expected_from:
            raise ValidationError(f"visit {number} is expected out before it is expected in")
        stamps = {
            field: (_timestamp(row, field) if _text(row, field) else "")
            for field in ("checked_in_at", "checked_out_at", "induction_ack_at")
        }
        badge = optional_text(_text(row, "badge_number"), field="badge number", max_length=40)
        cancel_reason = optional_text(_text(row, "cancel_reason"), field="cancel reason")
        _check_stamps(
            f"visit {number}",
            status,
            stamps,
            {
                "checked_in_at": ("checked_in", "checked_out"),
                "checked_out_at": ("checked_out",),
            },
        )
        if status in ("checked_in", "checked_out"):
            if not badge:
                raise ValidationError(f"visit {number} is {status} but holds no badge")
            if not stamps["induction_ack_at"]:
                raise ValidationError(
                    f"visit {number} is {status} but never acknowledged the induction"
                )
        if stamps["induction_ack_at"] > stamps["checked_in_at"] and stamps["checked_in_at"]:
            raise ValidationError(f"visit {number} acknowledged the induction after check-in")
        if stamps["checked_out_at"] and stamps["checked_out_at"] < stamps["checked_in_at"]:
            raise ValidationError(f"visit {number} checked out before it checked in")
        if cancel_reason and status not in ("cancelled", "no_show"):
            raise ValidationError(f"visit {number} is {status} but carries a cancel reason")
        company_code = _optional_code(row, "company_code")
        site_code = _optional_code(row, "site_code")
        values = (
            require_text(_text(row, "visitor_name"), field="visitor name"),
            _resolve_code_optional(imp.conn, "visitor_companies", "visitor company", company_code),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            require_text(_text(row, "host"), field="host"),
            require_text(_text(row, "purpose"), field="purpose"),
            status,
            expected_from,
            expected_until,
            stamps["checked_in_at"],
            stamps["checked_out_at"],
            badge,
            stamps["induction_ack_at"],
            _flag(row, "escort_required", default=0),
            optional_text(_text(row, "vehicle_plate"), field="vehicle plate", max_length=20),
            cancel_reason,
        )
        existing_row = _existing_row(imp.conn, "visits", "number", number)
        numbered_upsert(
            imp,
            "visits",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"visit {number}",
            terminal_statuses=("checked_out", "cancelled", "no_show"),
        )

    imp._each("visits", rows, handle)


def validate_visitor_coherence(imp: _Importer, visit_rows: list[Any]) -> None:
    """Re-judge the gate invariants for visits this import created.

    One checked-in holder per badge and one on-site visit per
    person and company: the partial unique index already stops a
    second badge holder landing, so a clash surfaces as a typed
    per-row error; the person rule has no index and is judged
    here across the whole checked-in board.
    """
    created = {key for entity, key in imp.created_keys if entity == "visits"}
    if not created:
        return
    rows = imp.conn.execute(
        "SELECT number, visitor_name, company_id, badge_number "
        "FROM visits WHERE status = 'checked_in'"
    ).fetchall()
    by_person: dict[tuple[str, int | None], list[str]] = {}
    for row in rows:
        person = (str(row["visitor_name"]).lower(), row["company_id"])
        by_person.setdefault(person, []).append(str(row["number"]))
    for (name, _company), numbers in sorted(by_person.items()):
        if len(numbers) > 1 and created.intersection(numbers):
            imp.errors.append(
                {
                    "entity": "visits",
                    "key": min(created.intersection(numbers)),
                    "error": (
                        f"{name} is checked in under more than one visit: "
                        + ", ".join(sorted(numbers))
                    ),
                }
            )
