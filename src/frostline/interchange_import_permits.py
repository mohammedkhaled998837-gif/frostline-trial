"""Permit handlers for snapshot import (format version 14).

Permits are keyed by number; hazards, controls, isolation points,
and timeline events carry no code of their own and are consumed
one-for-one identical under their permit. A closed or cancelled
permit is terminal: an identical re-import converges, any rewrite
is refused, and new children under a pre-existing terminal permit
are refused unless the permit arrives in the same document.
Lifecycle stamps must tell the same story as the status, the
validity window keeps the service's fourteen-day cap, and issuer
and acceptor stay different people. The chamber conflict rule is
re-judged for permits this import created, so a restore cannot
double-book a chamber against live work.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _child_upsert,
    _consume_sibling,
    _existing_row,
    _optional_code,
    _parent_row,
    _resolve_code_optional,
    _siblings,
    _site_chamber,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.permits_common import (
    ISOLATION_METHODS,
    LIVE_STATUSES,
    MAX_VALIDITY_DAYS,
    PERMIT_STATUSES,
    PERMIT_TYPES,
    RISK_LEVELS,
)
from frostline.timeutil import parse_ts
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

TERMINAL_PERMIT_STATUSES = ("closed", "cancelled")
EVENT_KINDS = (
    "created",
    "issued",
    "accepted",
    "suspended",
    "resumed",
    "extended",
    "closed",
    "cancelled",
)


def _opt_stamp(row: dict[str, Any], field: str) -> str:
    return _timestamp(row, field) if _text(row, field) else ""


def import_permits(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "permit_type",
        "site_id",
        "chamber_id",
        "location_detail",
        "work_description",
        "issuer",
        "acceptor",
        "status",
        "valid_from",
        "valid_until",
        "issued_at",
        "accepted_at",
        "suspended_at",
        "suspension_reason",
        "closed_at",
        "closed_by",
        "handback_note",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="permit number")
        status = require_choice(
            _text(row, "status", default="draft"), PERMIT_STATUSES, field="status"
        )
        valid_from = _timestamp(row, "valid_from")
        valid_until = _timestamp(row, "valid_until")
        if valid_until <= valid_from:
            raise ValidationError(f"permit {number} ends before it starts")
        if parse_ts(valid_until) - parse_ts(valid_from) > timedelta(days=MAX_VALIDITY_DAYS):
            raise ValidationError(
                f"permit {number} runs longer than {MAX_VALIDITY_DAYS} days; "
                "longer work is re-assessed and re-issued"
            )
        issuer = require_text(_text(row, "issuer"), field="issuer", max_length=120)
        acceptor = require_text(_text(row, "acceptor"), field="acceptor", max_length=120)
        if issuer.casefold() == acceptor.casefold():
            raise ValidationError(f"permit {number} issuer and acceptor must be different people")
        stamps = {
            field: _opt_stamp(row, field)
            for field in ("issued_at", "accepted_at", "suspended_at", "closed_at")
        }
        suspension_reason = optional_text(
            _text(row, "suspension_reason"), field="suspension reason"
        )
        handback_note = optional_text(_text(row, "handback_note"), field="handback note")
        cancel_reason = optional_text(_text(row, "cancel_reason"), field="cancel reason")
        # A cancelled permit may or may not have been issued, and
        # a closed one may never have been accepted, so those two
        # stamps are judged by hand; the rest are exact.
        if status != "cancelled" and (status != "draft") != bool(stamps["issued_at"]):
            raise ValidationError(f"permit {number} is {status} but its issued_at disagrees")
        if status in ("active", "suspended") and not stamps["accepted_at"]:
            raise ValidationError(f"permit {number} is {status} but has no accepted_at")
        if status in ("draft", "issued", "cancelled") and stamps["accepted_at"]:
            raise ValidationError(f"permit {number} is {status} but carries an accepted_at")
        _check_stamps(
            f"permit {number}",
            status,
            {
                **stamps,
                "suspension_reason": suspension_reason,
                "handback_note": handback_note,
                "cancel_reason": cancel_reason,
            },
            {
                "suspended_at": ("suspended",),
                "suspension_reason": ("suspended",),
                "closed_at": ("closed",),
                "handback_note": ("closed",),
                "cancel_reason": ("cancelled",),
            },
        )
        if not _optional_code(row, "site_code") and not _optional_code(row, "chamber_code"):
            raise ValidationError(f"permit {number} names neither a site nor a chamber")
        site_code, _chamber_code, chamber_id = _site_chamber(imp, row, noun="permit", number=number)
        values = (
            require_choice(_text(row, "permit_type"), PERMIT_TYPES, field="permit type"),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            chamber_id,
            optional_text(_text(row, "location_detail"), field="location detail"),
            require_text(_text(row, "work_description"), field="work description", max_length=1000),
            issuer,
            acceptor,
            status,
            valid_from,
            valid_until,
            stamps["issued_at"],
            stamps["accepted_at"],
            stamps["suspended_at"],
            suspension_reason,
            stamps["closed_at"],
            optional_text(_text(row, "closed_by"), field="closed by", max_length=120),
            handback_note,
            cancel_reason,
        )
        existing_row = _existing_row(imp.conn, "permits", "number", number)
        numbered_upsert(
            imp,
            "permits",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"permit {number}",
            terminal_statuses=TERMINAL_PERMIT_STATUSES,
        )

    imp._each("permits", rows, handle)


def _permit_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "permit_number"), field="permit number")
    return _parent_row(imp.conn, "permits", "number", number, "permit")


def consumed_child(
    imp: _Importer,
    entity: str,
    state: dict[tuple[str, int], tuple[list[Any], set[int]]],
    *,
    table: str,
    parent_field: str,
    parent: Any,
    parent_entity: str,
    parent_key: str,
    terminal_statuses: tuple[str, ...],
    label: str,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    """Import one code-less child, consumed one-for-one identical.

    Siblings are read once per parent before this import inserts
    its own rows, so identical children in one document stay two
    records instead of collapsing onto the first insert. Shared
    with the risk handlers, whose controls and actions key the
    same way.
    """
    parent_id = int(parent["id"])
    siblings, consumed = state.setdefault(
        (entity, parent_id),
        (_siblings(imp.conn, table, parent_field, parent_id), set()),
    )
    existing_row = _consume_sibling(siblings, consumed, fields, values)
    _child_upsert(
        imp,
        entity,
        f"{parent_key}/child",
        existing_row,
        parent=(parent_entity, parent_key, str(parent["status"]), terminal_statuses, label),
        table=table,
        fields=fields,
        values=values,
        insert_prefix=(parent_field,),
        insert_values=(parent_id, *values),
    )


def _permit_child(
    imp: _Importer,
    entity: str,
    *,
    state: dict[tuple[str, int], tuple[list[Any], set[int]]],
    permit: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    consumed_child(
        imp,
        entity,
        state,
        table=entity,
        parent_field="permit_id",
        parent=permit,
        parent_entity="permits",
        parent_key=str(permit["number"]),
        terminal_statuses=TERMINAL_PERMIT_STATUSES,
        label=f"permit {permit['number']} is {permit['status']}",
        fields=fields,
        values=values,
    )


def import_permit_hazards(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = ("description", "risk_level", "created_at")

    def handle(row: dict[str, Any]) -> None:
        permit = _permit_parent(imp, row)
        values = (
            require_text(_text(row, "description"), field="hazard description", max_length=1000),
            require_choice(
                _text(row, "risk_level", default="medium"), RISK_LEVELS, field="risk level"
            ),
            _timestamp(row, "created_at"),
        )
        _permit_child(
            imp, "permit_hazards", state=state, permit=permit, fields=fields, values=values
        )

    imp._each("permit_hazards", rows, handle)


def import_permit_controls(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = ("description", "confirmed_at", "confirmed_by", "created_at")

    def handle(row: dict[str, Any]) -> None:
        permit = _permit_parent(imp, row)
        confirmed_at = _opt_stamp(row, "confirmed_at")
        confirmed_by = optional_text(
            _text(row, "confirmed_by"), field="confirmed by", max_length=120
        )
        if bool(confirmed_at) != bool(confirmed_by):
            raise ValidationError("a control confirmation carries both its stamp and who confirmed")
        values = (
            require_text(_text(row, "description"), field="control description", max_length=1000),
            confirmed_at,
            confirmed_by,
            _timestamp(row, "created_at"),
        )
        _permit_child(
            imp, "permit_controls", state=state, permit=permit, fields=fields, values=values
        )

    imp._each("permit_controls", rows, handle)


def import_permit_isolations(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = (
        "point",
        "method",
        "lock_reference",
        "isolated_at",
        "isolated_by",
        "restored_at",
        "restored_by",
        "created_at",
    )

    def handle(row: dict[str, Any]) -> None:
        permit = _permit_parent(imp, row)
        isolated_at = _opt_stamp(row, "isolated_at")
        isolated_by = optional_text(_text(row, "isolated_by"), field="isolated by", max_length=120)
        restored_at = _opt_stamp(row, "restored_at")
        restored_by = optional_text(_text(row, "restored_by"), field="restored by", max_length=120)
        if bool(isolated_at) != bool(isolated_by):
            raise ValidationError("an isolation carries both its stamp and who applied it")
        if bool(restored_at) != bool(restored_by):
            raise ValidationError("a restoration carries both its stamp and who restored it")
        if restored_at and not isolated_at:
            raise ValidationError("an isolation cannot be restored before it is applied")
        if restored_at and restored_at < isolated_at:
            raise ValidationError("an isolation was restored before it was applied")
        values = (
            require_text(_text(row, "point"), field="isolation point", max_length=200),
            require_choice(
                _text(row, "method", default="lockout"), ISOLATION_METHODS, field="method"
            ),
            optional_text(_text(row, "lock_reference"), field="lock reference", max_length=120),
            isolated_at,
            isolated_by,
            restored_at,
            restored_by,
            _timestamp(row, "created_at"),
        )
        _permit_child(
            imp, "permit_isolations", state=state, permit=permit, fields=fields, values=values
        )

    imp._each("permit_isolations", rows, handle)


def import_permit_events(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = ("kind", "at", "actor_name", "note")

    def handle(row: dict[str, Any]) -> None:
        permit = _permit_parent(imp, row)
        values = (
            require_choice(_text(row, "kind"), EVENT_KINDS, field="event kind"),
            _timestamp(row, "at"),
            optional_text(_text(row, "actor_name"), field="actor", max_length=120),
            optional_text(_text(row, "note"), field="note"),
        )
        _permit_child(
            imp, "permit_events", state=state, permit=permit, fields=fields, values=values
        )

    imp._each("permit_events", rows, handle)


def validate_permit_coherence(imp: _Importer, permit_rows: list[Any]) -> None:
    """Re-judge chamber conflicts and issue gates for new permits.

    A live permit holds its chamber: two live permits whose
    windows overlap in one chamber is a double-booking the
    service refuses at issue. An issued-or-later permit also
    passed the hazard and control gates, so its record must
    still show them.
    """
    created = {key for entity, key in imp.created_keys if entity == "permits"}
    if not created:
        return
    rows = imp.conn.execute(
        "SELECT number, chamber_id, valid_from, valid_until, status "
        "FROM permits WHERE status IN (?, ?, ?) "
        "AND chamber_id IS NOT NULL ORDER BY chamber_id, valid_from, number",
        LIVE_STATUSES,
    ).fetchall()
    for index, row in enumerate(rows):
        for other in rows[index + 1 :]:
            if int(other["chamber_id"]) != int(row["chamber_id"]):
                break
            if str(other["valid_from"]) >= str(row["valid_until"]):
                break
            numbers = {str(row["number"]), str(other["number"])}
            if created.intersection(numbers):
                imp.errors.append(
                    {
                        "entity": "permits",
                        "key": min(created.intersection(numbers)),
                        "error": (
                            f"permits {row['number']} and {other['number']} "
                            "overlap live in the same chamber"
                        ),
                    }
                )
    for number in sorted(created):
        permit = _existing_row(imp.conn, "permits", "number", number)
        if permit is None or str(permit["status"]) in ("draft", "cancelled"):
            continue
        hazards = imp.conn.execute(
            "SELECT COUNT(*) AS n FROM permit_hazards WHERE permit_id = ?",
            (int(permit["id"]),),
        ).fetchone()
        unconfirmed = imp.conn.execute(
            "SELECT COUNT(*) AS n FROM permit_controls WHERE permit_id = ? AND confirmed_at = ''",
            (int(permit["id"]),),
        ).fetchone()
        controls = imp.conn.execute(
            "SELECT COUNT(*) AS n FROM permit_controls WHERE permit_id = ?",
            (int(permit["id"]),),
        ).fetchone()
        if int(hazards["n"]) == 0 or int(controls["n"]) == 0 or int(unconfirmed["n"]) > 0:
            imp.errors.append(
                {
                    "entity": "permits",
                    "key": number,
                    "error": (
                        f"permit {number} is {permit['status']} but its hazards "
                        "or confirmed controls do not pass the issue gate"
                    ),
                }
            )
