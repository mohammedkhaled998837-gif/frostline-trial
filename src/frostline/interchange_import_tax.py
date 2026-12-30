"""Tax handlers for snapshot import (format version 7).

Jurisdictions are keyed by code, rules by jurisdiction, charge
kind, and window start, profiles by customer, and invoice tax
lines by invoice number and charge kind. A retired jurisdiction
or rule is terminal: an identical re-import converges, any rewrite
is refused, and new rules or profiles cannot point at a
pre-existing retired jurisdiction (restoring finished history into
a fresh database still works, because the jurisdiction arrives in
the same document).

Validation mirrors the tax service: active rule windows for one
jurisdiction and kind never overlap, an exemption carries both its
certificate and expiry (and a non-exempt profile carries neither),
and an invoice tax line's tax is the exact half-up figure its
taxable amount and rate produce. Invoices are not snapshot
entities, so a tax line links only when its invoice already
exists; the breakdown is recorded history and cannot be rewritten.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _flag,
    _int,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _resolve_code,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.money import tax_cents
from frostline.tax import CHARGE_KINDS, RULE_KINDS
from frostline.timeutil import parse_date
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_STATUSES = ("active", "retired")
_SOURCES = ("rule", "all_rule", "rate_card", "exempt")
_OPEN_ENDED = "9999-12-31"


def _retired_agreement(label: str, status: str, retired_at: str) -> None:
    if (status == "retired") != bool(retired_at):
        raise ValidationError(f"{label} is {status} but its retired_at disagrees")


def import_tax_jurisdictions(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="jurisdiction code")
        status = require_choice(_text(row, "status", default="active"), _STATUSES, field="status")
        retired_at = _opt_timestamp(row, "retired_at")
        _retired_agreement(f"jurisdiction {code}", status, retired_at)
        values = (
            require_text(_text(row, "name"), field="jurisdiction name"),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "tax_jurisdictions", "code", code)
        _terminal_field_upsert(
            imp,
            "tax_jurisdictions",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"tax jurisdiction {code}",
            terminal_statuses=("retired",),
            key_field="code",
            insert_split=3,
        )

    imp._each("tax_jurisdictions", rows, handle)


def import_tax_rules(imp: _Importer, rows: list[Any]) -> None:
    fields = ("rate_bps", "valid_to", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        jurisdiction_code = require_code(_text(row, "jurisdiction_code"), field="jurisdiction_code")
        jurisdiction = _parent_row(
            imp.conn, "tax_jurisdictions", "code", jurisdiction_code, "tax jurisdiction"
        )
        kind = require_choice(_text(row, "charge_kind"), RULE_KINDS, field="charge kind")
        valid_from = parse_date(_text(row, "valid_from"), field="valid from").isoformat()
        valid_to = _opt_date(row, "valid_to")
        if valid_to and valid_to < valid_from:
            raise ValidationError(
                f"tax rule {jurisdiction_code}/{kind} ends {valid_to} before it starts {valid_from}"
            )
        status = require_choice(_text(row, "status", default="active"), _STATUSES, field="status")
        retired_at = _opt_timestamp(row, "retired_at")
        label = f"tax rule {jurisdiction_code}/{kind} from {valid_from}"
        _retired_agreement(label, status, retired_at)
        values = (
            require_int_range(_int(row, "rate_bps"), field="tax rate", minimum=0, maximum=10000),
            valid_to,
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        candidates = imp.conn.execute(
            "SELECT * FROM tax_rules WHERE jurisdiction_id = ? "
            "AND charge_kind = ? AND valid_from = ? ORDER BY id",
            (int(jurisdiction["id"]), kind, valid_from),
        ).fetchall()
        # A retired rule and its active replacement can share the
        # key; the identical row is the one this document means.
        existing_row = next(
            (c for c in candidates if values == tuple(c[field] for field in fields)),
            candidates[0] if candidates else None,
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            str(jurisdiction["status"]) == "retired"
            and not imp.was_created("tax_jurisdictions", jurisdiction_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise ValidationError(
                f"tax jurisdiction {jurisdiction_code} is retired; new rules cannot be added to it"
            )
        if status == "active":
            clash = imp.conn.execute(
                "SELECT valid_from, valid_to FROM tax_rules "
                "WHERE jurisdiction_id = ? AND charge_kind = ? "
                "AND status = 'active' AND valid_from <= ? "
                "AND (valid_to = '' OR valid_to >= ?) AND id <> ? LIMIT 1",
                (
                    int(jurisdiction["id"]),
                    kind,
                    valid_to or _OPEN_ENDED,
                    valid_from,
                    existing if existing is not None else -1,
                ),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"an active {kind} rule for {jurisdiction_code} "
                    f"already covers {clash['valid_from']} to "
                    f"{clash['valid_to'] or 'open-ended'}"
                )
        _terminal_field_upsert(
            imp,
            "tax_rules",
            f"{jurisdiction_code}/{kind}/{valid_from}",
            existing_row,
            table="tax_rules",
            fields=fields,
            values=values,
            insert_prefix=("jurisdiction_id", "charge_kind", "valid_from"),
            insert_suffix=("created_at",),
            insert_split=3,
            insert_values=(
                int(jurisdiction["id"]),
                kind,
                valid_from,
                *values[:3],
                _timestamp(row, "created_at"),
                values[3],
                values[4],
            ),
            label=label,
            terminal_statuses=("retired",),
        )

    imp._each("tax_rules", rows, handle)


def import_customer_tax_profiles(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "jurisdiction_id",
        "exempt",
        "exemption_certificate",
        "exemption_expires_on",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        jurisdiction_code = require_code(_text(row, "jurisdiction_code"), field="jurisdiction_code")
        jurisdiction = _parent_row(
            imp.conn, "tax_jurisdictions", "code", jurisdiction_code, "tax jurisdiction"
        )
        exempt = _flag(row, "exempt", default=0)
        certificate = optional_text(
            _text(row, "exemption_certificate"),
            field="exemption certificate",
            max_length=120,
        )
        expires = _opt_date(row, "exemption_expires_on")
        if exempt and (not certificate or not expires):
            raise ValidationError(
                f"profile for {customer_code} is exempt but lacks a certificate or its expiry date"
            )
        if not exempt and (certificate or expires):
            raise ValidationError(
                f"profile for {customer_code} carries exemption fields but is not exempt"
            )
        values = (
            int(jurisdiction["id"]),
            exempt,
            certificate,
            expires,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM customer_tax_profiles WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            str(jurisdiction["status"]) == "retired"
            and not imp.was_created("tax_jurisdictions", jurisdiction_code)
            and not identical
            and (existing_row is None or imp.on_conflict == "update")
        ):
            raise ValidationError(
                f"tax jurisdiction {jurisdiction_code} is retired; new profiles cannot point at it"
            )
        # The profile primary key is the customer itself, so the
        # update cannot use the shared id-keyed upsert shape.
        imp.upsert(
            "customer_tax_profiles",
            customer_code,
            customer_id if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO customer_tax_profiles (customer_id, "
                "jurisdiction_id, exempt, exemption_certificate, "
                "exemption_expires_on, note, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(customer_id, *values, _timestamp(row, "updated_at")),
            update_sql=(
                "UPDATE customer_tax_profiles SET jurisdiction_id = ?, "
                "exempt = ?, exemption_certificate = ?, "
                "exemption_expires_on = ?, note = ?, updated_at = ? "
                "WHERE customer_id = ?"
            ),
            update_params=(*values, _timestamp(row, "updated_at"), customer_id),
        )

    imp._each("customer_tax_profiles", rows, handle)


def import_invoice_tax_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("taxable_cents", "tax_cents", "reason")

    def handle(row: dict[str, Any]) -> None:
        invoice_number = require_code(_text(row, "invoice_number"), field="invoice_number")
        invoice = _existing_row(imp.conn, "invoices", "number", invoice_number)
        if invoice is None:
            raise NotFoundError("invoice", invoice_number)
        jurisdiction_code = require_code(_text(row, "jurisdiction_code"), field="jurisdiction_code")
        _parent_row(imp.conn, "tax_jurisdictions", "code", jurisdiction_code, "tax jurisdiction")
        kind = require_choice(_text(row, "charge_kind"), CHARGE_KINDS, field="charge kind")
        rate = require_int_range(_int(row, "rate_bps"), field="tax rate", minimum=0, maximum=10000)
        source = require_choice(_text(row, "source"), _SOURCES, field="source")
        taxable = _int(row, "taxable_cents")
        tax = _int(row, "tax_cents")
        reason = optional_text(_text(row, "reason"), field="reason")
        label = f"invoice {invoice_number} {kind} tax line"
        if source == "exempt":
            if rate or tax or not reason:
                raise ValidationError(f"{label} is exempt but carries a rate, tax, or no reason")
        elif tax != tax_cents(taxable, rate):
            raise ValidationError(
                f"{label} tax {tax} is not the exact half-up figure "
                f"for {taxable} cents at {rate} bps"
            )
        values = (taxable, tax, reason)
        existing_row = imp.conn.execute(
            "SELECT * FROM invoice_tax_lines WHERE invoice_id = ? "
            "AND jurisdiction_code = ? AND charge_kind = ? "
            "AND rate_bps = ? AND source = ? ORDER BY id",
            (int(invoice["id"]), jurisdiction_code, kind, rate, source),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None

        def before_update() -> None:
            if values != tuple(existing_row[field] for field in fields):
                raise StateError(f"{label} is recorded history; snapshot import cannot rewrite it")

        imp.upsert(
            "invoice_tax_lines",
            f"{invoice_number}/{kind}",
            existing,
            insert_sql=(
                "INSERT INTO invoice_tax_lines (invoice_id, "
                "jurisdiction_code, charge_kind, taxable_cents, "
                "rate_bps, tax_cents, source, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                int(invoice["id"]),
                jurisdiction_code,
                kind,
                taxable,
                rate,
                tax,
                source,
                reason,
            ),
            update_sql=(
                "UPDATE invoice_tax_lines SET taxable_cents = ?, "
                "tax_cents = ?, reason = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("invoice_tax_lines", rows, handle)
