"""Insurance handlers for snapshot import (format version 6).

Policies are keyed by code, claims by number, lines and evidence
under their claim. A cancelled policy and a denied or closed claim
are terminal: an identical re-import converges, any rewrite is
refused, and new or changed lines or evidence cannot be added under
a pre-existing finished claim (restoring finished history into a
fresh database still works, because the claim arrives in the same
document). Lines are draft-only, exactly as the service allows.

Damage events are not snapshot entities, so a line names its event
operationally (lot, location, quantity, reason, disposition,
status, reporter, report time) and links only when that event
already exists; an event already carried by another live claim is
refused, so the same loss cannot be recovered twice. Money mirrors
the service: the deductible snapshot travels with the claim, and
after lines land the approved amount is checked against the net
claimed amount and the aggregate policy limit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.claims_common import CLAIM_STATUSES, COVERAGE_KINDS, TERMINAL_STATUSES
from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_row,
    _int,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _text,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.timeutil import normalize_ts, parse_date, today_utc
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_DECIDED = ("approved", "partially_approved", "denied", "paid", "closed")
_APPROVED = ("approved", "partially_approved", "paid", "closed")


def import_insurance_claims(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "policy_id",
        "cause",
        "status",
        "incident_start_at",
        "incident_end_at",
        "description",
        "deductible_cents",
        "approved_cents",
        "payout_cents",
        "payout_date",
        "payout_reference",
        "decision_note",
        "created_by",
        "submitted_at",
        "decided_at",
        "paid_at",
        "closed_at",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="claim number")
        policy_code = require_code(_text(row, "policy_code"), field="policy_code")
        policy = _parent_row(
            imp.conn, "insurance_policies", "code", policy_code, "insurance policy"
        )
        cause = require_choice(_text(row, "cause"), COVERAGE_KINDS, field="cause")
        if cause != str(policy["coverage_kind"]):
            raise ValidationError(
                f"claim {number} cause {cause} does not match policy "
                f"{policy_code} coverage {policy['coverage_kind']}"
            )
        status = require_choice(
            _text(row, "status", default="draft"), CLAIM_STATUSES, field="status"
        )
        incident_start = normalize_ts(_text(row, "incident_start_at"), field="incident start")
        incident_end = normalize_ts(_text(row, "incident_end_at"), field="incident end")
        if incident_end < incident_start:
            raise ValidationError(f"claim {number} incident ends before it starts")
        if incident_start[:10] < str(policy["valid_from"]) or incident_end[:10] > str(
            policy["valid_to"]
        ):
            raise ValidationError(
                f"claim {number} incident falls outside policy {policy_code} "
                f"validity {policy['valid_from']} to {policy['valid_to']}"
            )
        stamps = {
            "submitted_at": _opt_timestamp(row, "submitted_at"),
            "decided_at": _opt_timestamp(row, "decided_at"),
            "paid_at": _opt_timestamp(row, "paid_at"),
            "closed_at": _opt_timestamp(row, "closed_at"),
        }
        _check_stamps(
            f"claim {number}",
            status,
            stamps,
            {
                "submitted_at": tuple(s for s in CLAIM_STATUSES if s != "draft"),
                "decided_at": _DECIDED,
                "paid_at": ("paid", "closed"),
                "closed_at": ("closed",),
            },
        )
        deductible = require_non_negative_int(_int(row, "deductible_cents"), field="deductible")
        approved = require_non_negative_int(_int(row, "approved_cents"), field="approved amount")
        payout = require_non_negative_int(_int(row, "payout_cents"), field="payout amount")
        if status in _APPROVED and approved <= 0:
            raise ValidationError(f"claim {number} is {status} but approves nothing")
        if status not in _APPROVED and approved:
            raise ValidationError(f"claim {number} is {status} but carries an approval")
        if payout > approved:
            raise ValidationError(f"claim {number} payout {payout} exceeds approved {approved}")
        if status in ("paid", "closed") and payout != approved:
            raise ValidationError(
                f"claim {number} is {status} but payout {payout} != approved {approved}"
            )
        payout_date = _opt_date(row, "payout_date")
        if payout and not payout_date:
            raise ValidationError(f"claim {number} carries a payout but no payout_date")
        if payout_date and parse_date(payout_date, field="payout date") > today_utc():
            raise ValidationError(f"claim {number} payout date {payout_date} is in the future")
        decision_note = optional_text(_text(row, "decision_note"), field="decision note")
        if status == "denied" and not decision_note:
            raise ValidationError(f"claim {number} is denied but carries no decision note")
        values = (
            int(policy["id"]),
            cause,
            status,
            incident_start,
            incident_end,
            optional_text(_text(row, "description"), field="description"),
            deductible,
            approved,
            payout,
            payout_date,
            optional_text(_text(row, "payout_reference"), field="payout reference"),
            decision_note,
            actor_name(_text(row, "created_by", default="operator")),
            stamps["submitted_at"],
            stamps["decided_at"],
            stamps["paid_at"],
            stamps["closed_at"],
        )
        existing_row = _existing_row(imp.conn, "insurance_claims", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            str(policy["status"]) == "cancelled"
            and not imp.was_created("insurance_policies", policy_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise ValidationError(
                f"policy {policy_code} is cancelled; new claims cannot be filed under it"
            )
        numbered_upsert(
            imp,
            "insurance_claims",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"claim {number}",
            terminal_statuses=TERMINAL_STATUSES,
            guard_stamps=False,
        )

    imp._each("insurance_claims", rows, handle)


from frostline.interchange_import_claims_policies import (  # noqa: E402
    import_insurance_policies,  # noqa: F401
)
