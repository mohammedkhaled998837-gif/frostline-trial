"""Insurance policy handlers for snapshot import (format version 6).

Split from :mod:`frostline.interchange_import_claims`: policies are
keyed by code and land before the claims under them. A cancelled
policy is terminal: an identical re-import converges, any rewrite is
refused. ``interchange_import_claims`` re-exports the handler so
existing callers keep one import path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.claims_common import COVERAGE_KINDS, POLICY_STATUSES
from frostline.errors import ConflictError, ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_row,
    _int,
    _lookup,
    _opt_timestamp,
    _terminal_field_upsert,
    _text,
)
from frostline.timeutil import parse_date
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_insurance_policies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "insurer",
        "coverage_kind",
        "deductible_cents",
        "limit_cents",
        "valid_from",
        "valid_to",
        "status",
        "note",
        "cancelled_at",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="policy code")
        status = require_choice(
            _text(row, "status", default="active"), POLICY_STATUSES, field="status"
        )
        cancelled_at = _opt_timestamp(row, "cancelled_at")
        _check_stamps(
            f"policy {code}",
            status,
            {"cancelled_at": cancelled_at},
            {"cancelled_at": ("cancelled",)},
        )
        deductible = require_non_negative_int(_int(row, "deductible_cents"), field="deductible")
        limit = require_positive_int(_int(row, "limit_cents"), field="limit")
        if deductible > limit:
            raise ValidationError(
                f"policy {code} deductible {deductible} exceeds its limit {limit}"
            )
        valid_from = parse_date(_text(row, "valid_from"), field="valid from").isoformat()
        valid_to = parse_date(_text(row, "valid_to"), field="valid to").isoformat()
        if valid_to < valid_from:
            raise ValidationError(f"policy {code} ends {valid_to} before it starts {valid_from}")
        values = (
            require_text(_text(row, "insurer"), field="insurer", max_length=200),
            require_choice(_text(row, "coverage_kind"), COVERAGE_KINDS, field="coverage kind"),
            deductible,
            limit,
            valid_from,
            valid_to,
            status,
            optional_text(_text(row, "note"), field="note"),
            cancelled_at,
        )
        existing_row = _existing_row(imp.conn, "insurance_policies", "code", code)
        existing = int(existing_row["id"]) if existing_row is not None else None
        held = _lookup(
            imp.conn,
            "SELECT COALESCE(SUM(approved_cents), 0) FROM insurance_claims "
            "WHERE policy_id = ? AND status IN "
            "('approved', 'partially_approved', 'paid', 'closed')",
            (existing,),
        )
        if (
            existing_row is not None
            and held is not None
            and limit < held
            and (
                imp.on_conflict == "update"
                or values != tuple(existing_row[field] for field in fields)
            )
        ):
            raise ConflictError(
                f"policy {code} limit {limit} is below the {held} cents already approved under it"
            )
        _terminal_field_upsert(
            imp,
            "insurance_policies",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"policy {code}",
            terminal_statuses=("cancelled",),
            key_field="code",
            insert_split=8,
        )

    imp._each("insurance_policies", rows, handle)
