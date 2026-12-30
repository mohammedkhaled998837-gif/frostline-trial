"""Onboarding handlers for snapshot import (format version 11).

Templates are keyed by code, template items by template and item
code, cases by number, and documents by case and item code. A
retired template and a rejected case are terminal: an identical
re-import converges, any rewrite is refused, and new items or
documents cannot land under a pre-existing finished parent.
Validation mirrors the onboarding service, including the
approval gate re-judged for cases this import created.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _check_retired,
    _existing_row,
    _field_upsert,
    _flag,
    _guard_child,
    _int,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _resolve_code,
    _stamped_upsert,
    _terminal_field_upsert,
    _text,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.onboarding_common import (
    APPROVE_OK,
    CASE_STATUSES,
    DOCUMENT_KINDS,
    DOCUMENT_STATUSES,
    RISK_RATINGS,
    TEMPLATE_STATUSES,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _identical(existing_row: Any, fields: tuple[str, ...], values: tuple[Any, ...]) -> bool:
    return existing_row is not None and values == tuple(existing_row[f] for f in fields)


def import_onboarding_templates(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "status", "review_interval_days", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="template code")
        status = require_choice(
            _text(row, "status", default="active"), TEMPLATE_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"template {code}", status, retired_at)
        values = (
            require_text(_text(row, "name"), field="template name"),
            status,
            require_int_range(
                _int(row, "review_interval_days", default=365),
                field="review interval days",
                minimum=30,
                maximum=1825,
            ),
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "onboarding_templates", "code", code)
        _terminal_field_upsert(
            imp,
            "onboarding_templates",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"template {code}",
            terminal_statuses=("retired",),
            key_field="code",
            insert_split=4,
        )

    imp._each("onboarding_templates", rows, handle)


def import_onboarding_template_items(imp: _Importer, rows: list[Any]) -> None:
    fields = ("label", "kind", "required", "requires_expiry")

    def handle(row: dict[str, Any]) -> None:
        template_code = require_code(_text(row, "template_code"), field="template code")
        template = _parent_row(
            imp.conn, "onboarding_templates", "code", template_code, "onboarding template"
        )
        item_code = require_code(_text(row, "item_code"), field="item code")
        values = (
            require_text(_text(row, "label"), field="item label"),
            require_choice(_text(row, "kind"), DOCUMENT_KINDS, field="kind"),
            _flag(row, "required"),
            _flag(row, "requires_expiry", default=0),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM onboarding_template_items WHERE template_id = ? AND item_code = ?",
            (int(template["id"]), item_code),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_child(
            imp,
            parent_entity="onboarding_templates",
            parent_key=template_code,
            parent_status=str(template["status"]),
            terminal_statuses=("retired",),
            label=f"template {template_code} is retired",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _field_upsert(
            imp,
            "onboarding_template_items",
            f"{template_code}/{item_code}",
            existing,
            table="onboarding_template_items",
            fields=fields,
            values=values,
            insert_prefix=("template_id", "item_code"),
            insert_values=(int(template["id"]), item_code, *values),
        )

    imp._each("onboarding_template_items", rows, handle)


def import_onboarding_cases(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "customer_id",
        "template_id",
        "status",
        "risk_rating",
        "submitted_at",
        "decided_at",
        "decision_reason",
        "approved_at",
        "next_review_at",
        "last_reviewed_at",
        "suspended_at",
        "suspension_reason",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="case number")
        customer_code = require_code(_text(row, "customer_code"), field="customer code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        template_code = require_code(_text(row, "template_code"), field="template code")
        template = _parent_row(
            imp.conn, "onboarding_templates", "code", template_code, "onboarding template"
        )
        status = require_choice(
            _text(row, "status", default="draft"), CASE_STATUSES, field="status"
        )
        risk = _text(row, "risk_rating").strip().lower()
        if risk:
            risk = require_choice(risk, RISK_RATINGS, field="risk rating")
        submitted_at = _opt_timestamp(row, "submitted_at")
        decided_at = _opt_timestamp(row, "decided_at")
        approved_at = _opt_timestamp(row, "approved_at")
        suspended_at = _opt_timestamp(row, "suspended_at")
        suspension_reason = optional_text(
            _text(row, "suspension_reason"), field="suspension reason"
        )
        expectations = {
            "draft": (False, False, False, False),
            "in_review": (True, False, False, False),
            "approved": (True, True, True, False),
            "rejected": (None, True, False, False),
            "suspended": (True, True, True, True),
        }[status]
        actual = (
            bool(submitted_at),
            bool(decided_at),
            bool(approved_at),
            bool(suspended_at),
        )
        if any(
            want is not None and want != got for want, got in zip(expectations, actual, strict=True)
        ):
            raise ValidationError(f"case {number} is {status} but its lifecycle stamps disagree")
        if (status == "suspended") != bool(suspension_reason):
            raise ValidationError(f"case {number} is {status} but its suspension reason disagrees")
        decision_reason = optional_text(_text(row, "decision_reason"), field="decision reason")
        if (status == "rejected") != bool(decision_reason):
            raise ValidationError(f"case {number} is {status} but its decision reason disagrees")
        if status in ("approved", "suspended") and not risk:
            raise ValidationError(f"case {number} is {status} without a risk rating")
        values = (
            customer_id,
            int(template["id"]),
            status,
            risk,
            submitted_at,
            decided_at,
            decision_reason,
            approved_at,
            _opt_date(row, "next_review_at"),
            _opt_date(row, "last_reviewed_at"),
            suspended_at,
            suspension_reason,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "onboarding_cases", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = _identical(existing_row, fields, values)
        if (
            str(template["status"]) == "retired"
            and not imp.was_created("onboarding_templates", template_code)
            and not identical
            and (
                existing is None
                or (
                    imp.on_conflict == "update"
                    and existing_row is not None
                    and int(existing_row["template_id"]) != int(template["id"])
                )
            )
        ):
            raise StateError(f"template {template_code} is retired; it opens no cases")
        if status != "rejected":
            live = imp.conn.execute(
                "SELECT number FROM onboarding_cases "
                "WHERE customer_id = ? AND status != 'rejected' "
                "AND number != ?",
                (customer_id, number),
            ).fetchone()
            if live is not None:
                raise StateError(
                    f"customer {customer_code} already has live case "
                    f"{live['number']}; case {number} cannot also be live"
                )
        numbered_upsert(
            imp,
            "onboarding_cases",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"case {number}",
            terminal_statuses=("rejected",),
        )

    imp._each("onboarding_cases", rows, handle)


def import_onboarding_documents(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "label",
        "kind",
        "required",
        "requires_expiry",
        "status",
        "reference",
        "issued_at",
        "expires_at",
        "verified_at",
        "verified_by",
        "rejection_reason",
        "waiver_reason",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        case_number = require_code(_text(row, "case_number"), field="case number")
        case = _parent_row(imp.conn, "onboarding_cases", "number", case_number, "onboarding case")
        item_code = require_code(_text(row, "item_code"), field="item code")
        status = require_choice(
            _text(row, "status", default="pending"), DOCUMENT_STATUSES, field="status"
        )
        requires_expiry = _flag(row, "requires_expiry", default=0)
        issued_at = _opt_date(row, "issued_at")
        expires_at = _opt_date(row, "expires_at")
        if issued_at and expires_at and expires_at < issued_at:
            raise ValidationError(f"document {item_code} expires before it was issued")
        if status == "verified" and requires_expiry and not expires_at:
            raise ValidationError(f"document {item_code} is verified but has no expiry date")
        verified_at = _opt_timestamp(row, "verified_at")
        rejection_reason = optional_text(_text(row, "rejection_reason"), field="rejection reason")
        waiver_reason = optional_text(_text(row, "waiver_reason"), field="waiver reason")
        if (status == "verified") != bool(verified_at):
            raise ValidationError(
                f"document {item_code} is {status} but its verified stamp disagrees"
            )
        if (status == "rejected") != bool(rejection_reason):
            raise ValidationError(
                f"document {item_code} is {status} but its rejection reason disagrees"
            )
        if (status == "waived") != bool(waiver_reason):
            raise ValidationError(
                f"document {item_code} is {status} but its waiver reason disagrees"
            )
        values = (
            require_text(_text(row, "label"), field="item label"),
            require_choice(_text(row, "kind"), DOCUMENT_KINDS, field="kind"),
            _flag(row, "required"),
            requires_expiry,
            status,
            optional_text(_text(row, "reference"), field="reference", max_length=120),
            issued_at,
            expires_at,
            verified_at,
            optional_text(_text(row, "verified_by"), field="verified by"),
            rejection_reason,
            waiver_reason,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM onboarding_documents WHERE case_id = ? AND item_code = ?",
            (int(case["id"]), item_code),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_child(
            imp,
            parent_entity="onboarding_cases",
            parent_key=case_number,
            parent_status=str(case["status"]),
            terminal_statuses=("rejected",),
            label=f"case {case_number} is rejected",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _stamped_upsert(
            imp,
            "onboarding_documents",
            f"{case_number}/{item_code}",
            existing,
            row=row,
            table="onboarding_documents",
            fields=fields,
            values=values,
            insert_prefix=("case_id", "item_code"),
            prefix_values=(int(case["id"]), item_code),
        )

    imp._each("onboarding_documents", rows, handle)


def validate_onboarding_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge the approval gate for cases this import created.

    An approved or suspended case claims every required document
    was verified or waived and unexpired on its approval date;
    a restored case whose paper does not support that is a
    document the service could never have produced. Expiry is
    judged at approval, not today, so old approvals restore.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("onboarding_cases", number):
            continue
        case = _existing_row(imp.conn, "onboarding_cases", "number", number)
        if case is None or str(case["status"]) not in ("approved", "suspended"):
            continue
        approved_date = str(case["approved_at"])[:10]
        blockers = imp.conn.execute(
            "SELECT item_code FROM onboarding_documents "
            "WHERE case_id = ? AND required = 1 AND ("
            "status NOT IN (?, ?) "
            "OR (status = 'verified' AND expires_at != '' "
            "AND expires_at < ?)) ORDER BY item_code",
            (int(case["id"]), APPROVE_OK[0], APPROVE_OK[1], approved_date),
        ).fetchall()
        if blockers:
            imp.errors.append(
                {
                    "entity": "onboarding_cases",
                    "key": number,
                    "error": f"case {number} is {case['status']} but required "
                    "document(s) were not verified and unexpired at "
                    "approval: " + ", ".join(str(b["item_code"]) for b in blockers),
                }
            )
