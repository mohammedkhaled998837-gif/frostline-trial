"""Claim line, evidence, and money handlers for snapshot import.

Split from :mod:`frostline.interchange_import_claims`: policies and
claims land first, then the lines that declare the loss and the
evidence that cites it. Damage events are not snapshot entities, so
a line names its event operationally and links only when that event
already exists; an event already carried by another live claim is
refused, so the same loss cannot be recovered twice. Lines are
draft-only, exactly as the service allows, and after they land the
approved amount is checked against the net claimed amount and the
aggregate policy limit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.claims_common import (
    EVIDENCE_KINDS,
    TERMINAL_STATUSES,
    _claimed_cents,
    _net_claimed_cents,
)
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _consume_sibling,
    _field_upsert,
    _guard_child,
    _int,
    _lookup,
    _optional_code,
    _parent_row,
    _required_timestamp,
    _resolve_lot,
    _siblings,
    _text,
    _timestamp,
)
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _damage_event_id(imp: _Importer, row: dict[str, Any], claim_id: int) -> int | None:
    """Resolve the operational damage-event key, or None for lot-only.

    Identical events are consumed one for one: the first candidate
    not already carried by another live claim wins, so two identical
    events claimed by two claims each land on their own event.
    """
    lot_code = _optional_code(row, "event_lot_code")
    if not lot_code:
        return None
    customer_code = require_code(_text(row, "event_customer_code"), field="event_customer_code")
    sku = require_code(_text(row, "event_sku"), field="event_sku")
    lot_id = _resolve_lot(imp.conn, customer_code, sku, lot_code)
    location_code = require_code(_text(row, "event_location_code"), field="event_location_code")
    location_id = _lookup(imp.conn, "SELECT id FROM locations WHERE code = ?", (location_code,))
    if location_id is None:
        raise NotFoundError("location", location_code)
    candidates = imp.conn.execute(
        "SELECT id, qty_units FROM damage_events WHERE lot_id = ? "
        "AND location_id = ? AND qty_units = ? AND reason = ? "
        "AND disposition = ? AND status = ? AND reported_by = ? "
        "AND reported_at = ? ORDER BY id",
        (
            lot_id,
            location_id,
            require_positive_int(_int(row, "event_qty_units"), field="event quantity"),
            require_text(_text(row, "event_reason"), field="event reason"),
            require_choice(
                _text(row, "event_disposition"),
                ("quarantine", "dispose", "return"),
                field="event disposition",
            ),
            require_choice(_text(row, "event_status"), ("open", "resolved"), field="event status"),
            actor_name(_text(row, "event_reported_by", default="operator")),
            _required_timestamp(row, "event_reported_at"),
        ),
    ).fetchall()
    if not candidates:
        raise NotFoundError("damage event", f"{customer_code}/{sku}/{lot_code} at {location_code}")
    for candidate in candidates:
        holder = imp.conn.execute(
            "SELECT c.number AS number FROM insurance_claim_lines l "
            "JOIN insurance_claims c ON c.id = l.claim_id "
            "WHERE l.damage_event_id = ? AND c.id <> ? "
            "AND c.status <> 'denied' LIMIT 1",
            (int(candidate["id"]), claim_id),
        ).fetchone()
        if holder is None:
            return int(candidate["id"])
    raise ConflictError(
        f"damage event on lot {lot_code} at {location_code} is already "
        "claimed on another live claim; the same loss cannot be "
        "recovered twice"
    )


def import_insurance_claim_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("damage_event_id", "lot_id", "qty_units", "unit_value_cents", "note")
    consumed: set[int] = set()

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "claim_number"), field="claim_number")
        claim = _parent_row(imp.conn, "insurance_claims", "number", number, "insurance claim")
        qty = require_positive_int(_int(row, "qty_units"), field="quantity")
        unit_value = require_non_negative_int(_int(row, "unit_value_cents"), field="unit value")
        event_id = _damage_event_id(imp, row, int(claim["id"]))
        lot_code = _optional_code(row, "lot_code")
        lot_id: int | None = None
        if lot_code:
            lot_id = _resolve_lot(
                imp.conn,
                require_code(_text(row, "customer_code"), field="customer_code"),
                require_code(_text(row, "sku"), field="sku"),
                lot_code,
            )
        if event_id is not None:
            event = _parent_row(imp.conn, "damage_events", "id", event_id, "damage event")
            if lot_id is not None and int(event["lot_id"]) != lot_id:
                raise ValidationError(
                    f"claim {number} line lot {lot_code} does not match its damage event's lot"
                )
            lot_id = int(event["lot_id"])
        if event_id is None and lot_id is None:
            raise ValidationError(f"claim {number} line must link a damage event, a lot, or both")
        values = (
            event_id,
            lot_id,
            qty,
            unit_value,
            optional_text(_text(row, "note"), field="note"),
        )
        siblings = _siblings(imp.conn, "insurance_claim_lines", "claim_id", int(claim["id"]))
        existing_row = _consume_sibling(siblings, consumed, fields, values)
        if existing_row is None:
            existing_row = next(
                (
                    sibling
                    for sibling in siblings
                    if int(sibling["id"]) not in consumed
                    and sibling["damage_event_id"] == event_id
                    and sibling["lot_id"] == lot_id
                ),
                None,
            )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is not None:
            consumed.add(existing)
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            str(claim["status"]) != "draft"
            and not imp.was_created("insurance_claims", number)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise ValidationError(
                f"claim {number} is {claim['status']}; lines can only "
                "change while the claim is a draft"
            )
        _guard_child(
            imp,
            parent_entity="insurance_claims",
            parent_key=number,
            parent_status=str(claim["status"]),
            terminal_statuses=TERMINAL_STATUSES,
            label=f"claim {number} is {claim['status']}",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        if event_id is not None:
            already = _lookup(
                imp.conn,
                "SELECT COALESCE(SUM(qty_units), 0) FROM insurance_claim_lines "
                "WHERE claim_id = ? AND damage_event_id = ? AND id <> ?",
                (int(claim["id"]), event_id, existing or 0),
            )
            event_qty = _lookup(
                imp.conn, "SELECT qty_units FROM damage_events WHERE id = ?", (event_id,)
            )
            if already is not None and event_qty is not None and already + qty > event_qty:
                raise ValidationError(
                    f"claim {number} claims {already + qty} units against a "
                    f"damage event that recorded {event_qty}"
                )
        _field_upsert(
            imp,
            "insurance_claim_lines",
            f"{number}/{lot_code or 'event'}/{qty}",
            existing,
            table="insurance_claim_lines",
            fields=fields,
            values=values,
            insert_prefix=("claim_id",),
            insert_values=(int(claim["id"]), *values),
        )

    imp._each("insurance_claim_lines", rows, handle)


def import_insurance_claim_evidence(imp: _Importer, rows: list[Any]) -> None:
    fields = ("excursion_id", "note")

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "claim_number"), field="claim_number")
        claim = _parent_row(imp.conn, "insurance_claims", "number", number, "insurance claim")
        kind = require_choice(_text(row, "kind"), EVIDENCE_KINDS, field="evidence kind")
        reference = require_text(
            _text(row, "reference"), field="evidence reference", max_length=200
        )
        excursion_id: int | None = None
        sensor_code = _optional_code(row, "excursion_sensor_code")
        if sensor_code:
            started = _required_timestamp(row, "excursion_started_at")
            excursion_id = _lookup(
                imp.conn,
                "SELECT ex.id FROM excursions ex "
                "JOIN sensors se ON se.id = ex.sensor_id "
                "WHERE se.code = ? AND ex.started_at = ?",
                (sensor_code, started),
            )
            if excursion_id is None:
                raise NotFoundError("excursion", f"{sensor_code} at {started}")
        if kind == "ncr":
            reference = reference.upper()
            if (
                _lookup(
                    imp.conn,
                    "SELECT id FROM quality_nonconformances WHERE number = ?",
                    (reference,),
                )
                is None
            ):
                raise NotFoundError("nonconformance", reference)
        values = (excursion_id, optional_text(_text(row, "note"), field="note"))
        existing_row = imp.conn.execute(
            "SELECT * FROM insurance_claim_evidence "
            "WHERE claim_id = ? AND kind = ? AND reference = ?",
            (int(claim["id"]), kind, reference),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            str(claim["status"]) in (*TERMINAL_STATUSES, "paid")
            and not imp.was_created("insurance_claims", number)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise ValidationError(
                f"claim {number} is {claim['status']}; evidence can no longer be added"
            )
        _field_upsert(
            imp,
            "insurance_claim_evidence",
            f"{number}/{kind}/{reference}",
            existing,
            table="insurance_claim_evidence",
            fields=fields,
            values=values,
            insert_prefix=("claim_id", "kind", "reference"),
            insert_suffix=("created_at",),
            insert_values=(
                int(claim["id"]),
                kind,
                reference,
                *values,
                _timestamp(row, "created_at"),
            ),
        )

    imp._each("insurance_claim_evidence", rows, handle)


def validate_claim_money(imp: _Importer, claim_rows: list[Any], line_rows: list[Any]) -> None:
    """Approval against net claimed and the aggregate limit.

    Runs after lines land, because the net amount is only known once
    every line is in. Only claims the document names are judged, so
    a partial document never condemns untouched history.
    """
    numbers = {
        str(row.get("number", "")).strip().upper() for row in claim_rows if isinstance(row, dict)
    } | {
        str(row.get("claim_number", "")).strip().upper()
        for row in line_rows
        if isinstance(row, dict)
    }
    policies: set[int] = set()
    for number in sorted(numbers):
        claim = imp.conn.execute(
            "SELECT c.*, p.code AS policy_code, p.limit_cents AS limit_cents "
            "FROM insurance_claims c "
            "JOIN insurance_policies p ON p.id = c.policy_id "
            "WHERE c.number = ?",
            (number,),
        ).fetchone()
        if claim is None:
            continue
        policies.add(int(claim["policy_id"]))
        claimed = _claimed_cents(imp.conn, int(claim["id"]))
        net = _net_claimed_cents(claimed, int(claim["deductible_cents"]), int(claim["limit_cents"]))
        approved = int(claim["approved_cents"])
        if approved > net:
            imp.errors.append(
                {
                    "entity": "insurance_claims",
                    "key": number,
                    "error": (
                        f"claim {number} approved {approved} exceeds the net "
                        f"claimed amount {net} (claimed {claimed}, "
                        f"deductible {claim['deductible_cents']}, "
                        f"limit {claim['limit_cents']})"
                    ),
                }
            )
        elif str(claim["status"]) == "approved" and approved != net:
            imp.errors.append(
                {
                    "entity": "insurance_claims",
                    "key": number,
                    "error": (
                        f"claim {number} is approved in full but {approved} "
                        f"is not the net claimed amount {net}"
                    ),
                }
            )
        elif str(claim["status"]) == "partially_approved" and approved >= net:
            imp.errors.append(
                {
                    "entity": "insurance_claims",
                    "key": number,
                    "error": (
                        f"claim {number} is partially approved but {approved} "
                        f"reaches the net claimed amount {net}"
                    ),
                }
            )
    for policy_id in sorted(policies):
        policy = _parent_row(imp.conn, "insurance_policies", "id", policy_id, "insurance policy")
        held = _lookup(
            imp.conn,
            "SELECT COALESCE(SUM(approved_cents), 0) FROM insurance_claims "
            "WHERE policy_id = ? AND status IN "
            "('approved', 'partially_approved', 'paid', 'closed')",
            (policy_id,),
        )
        if held is not None and held > int(policy["limit_cents"]):
            imp.errors.append(
                {
                    "entity": "insurance_policies",
                    "key": str(policy["code"]),
                    "error": (
                        f"policy {policy['code']} approvals held {held} "
                        f"exceed its aggregate limit {policy['limit_cents']}"
                    ),
                }
            )
