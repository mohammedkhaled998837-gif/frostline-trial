"""Currency handlers for snapshot import (format version 9).

Currencies are keyed by ISO code, FX rates by ordered pair and
window start, rate-card assignments by the card named
operationally (customer, name, effective window; rate cards are
not snapshot entities), and invoice currency records by invoice
number (invoices likewise link only when they already exist). A
retired currency or FX rate is terminal: an identical re-import
converges, any rewrite is refused, and new FX rates or rate-card
assignments cannot point at a pre-existing retired currency
(restoring finished history into a fresh database still works,
because the currency arrives in the same document).

Validation mirrors the currency service: exactly one base
currency, which is never retired; active FX windows for one
ordered pair never overlap; and an invoice snapshot's base
figures are the exact conversions of the invoice's own subtotal
and tax at the recorded rate. The snapshot is history: a draft
record may gain its snapshot, nothing else may be rewritten.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.currency import (
    CURRENCY_STATUSES,
    MAX_AMOUNT_MINOR,
    MAX_RATE_PART,
    _currency_code,
    convert_minor,
)
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _check_retired,
    _existing_row,
    _flag,
    _int,
    _opt_int,
    _opt_timestamp,
    _optional_code,
    _pick_candidate,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.timeutil import parse_date
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_OPEN_ENDED = "9999-12-31"


def import_currencies(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "minor_units", "is_base", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = _currency_code(_text(row, "code"))
        status = require_choice(
            _text(row, "status", default="active"), CURRENCY_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"currency {code}", status, retired_at)
        is_base = _flag(row, "is_base", default=0)
        if is_base and status == "retired":
            raise ValidationError(f"currency {code} is the base currency and cannot be retired")
        if "minor_units" not in row:
            raise ValidationError(
                f"currency {code} minor_units is missing; state the exponent "
                "(2 for cents, 0 for yen) instead of assuming one"
            )
        values = (
            require_text(_text(row, "name"), field="currency name"),
            require_int_range(
                _int(row, "minor_units"),
                field="minor units",
                minimum=0,
                maximum=4,
            ),
            is_base,
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "currencies", "code", code)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if is_base and not identical and (existing is None or imp.on_conflict == "update"):
            clash = imp.conn.execute(
                "SELECT code FROM currencies WHERE is_base = 1 AND id <> ?",
                (existing if existing is not None else -1,),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"{clash['code']} is already the base currency; {code} cannot also be the base"
                )
        if status == "retired" and existing is not None and not identical:
            assigned = imp.conn.execute(
                "SELECT COUNT(*) AS n FROM rate_card_currencies "
                "JOIN rate_cards ON rate_cards.id = rate_card_currencies.rate_card_id "
                "WHERE rate_card_currencies.currency_id = ? AND rate_cards.active = 1",
                (existing,),
            ).fetchone()
            if assigned is not None and int(assigned["n"]) > 0 and imp.on_conflict == "update":
                raise StateError(
                    f"currency {code} still prices {int(assigned['n'])} active "
                    "rate card(s); reassign or deactivate them first"
                )
        _terminal_field_upsert(
            imp,
            "currencies",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"currency {code}",
            terminal_statuses=("retired",),
            key_field="code",
            insert_split=5,
        )

    imp._each("currencies", rows, handle)


def _currency_parent(imp: _Importer, row: dict[str, Any], field: str) -> Any:
    code = _currency_code(_text(row, field), field=field.replace("_", " "))
    currency = _existing_row(imp.conn, "currencies", "code", code)
    if currency is None:
        raise NotFoundError("currency", code)
    return currency


def _guard_retired_currency(
    imp: _Importer, currency: Any, *, identical: bool, existing: int | None, what: str
) -> None:
    code = str(currency["code"])
    if (
        str(currency["status"]) == "retired"
        and not imp.was_created("currencies", code)
        and not identical
        and (existing is None or imp.on_conflict == "update")
    ):
        raise StateError(f"currency {code} is retired; {what}")


def import_fx_rates(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "rate_numerator",
        "rate_denominator",
        "valid_to",
        "source",
        "status",
        "retired_at",
    )

    def handle(row: dict[str, Any]) -> None:
        from_currency = _currency_parent(imp, row, "from_currency_code")
        to_currency = _currency_parent(imp, row, "to_currency_code")
        if int(from_currency["id"]) == int(to_currency["id"]):
            raise ValidationError("FX rate needs two different currencies")
        label = f"FX rate {from_currency['code']}->{to_currency['code']}"
        numerator = require_positive_int(_int(row, "rate_numerator"), field="rate numerator")
        denominator = require_positive_int(_int(row, "rate_denominator"), field="rate denominator")
        if numerator > MAX_RATE_PART or denominator > MAX_RATE_PART:
            raise ValidationError(
                f"FX rate parts cannot exceed {MAX_RATE_PART}, got {numerator}/{denominator}"
            )
        valid_from = parse_date(_text(row, "valid_from"), field="valid from").isoformat()
        valid_to = ""
        if _text(row, "valid_to").strip():
            valid_to = parse_date(_text(row, "valid_to"), field="valid to").isoformat()
            if valid_to < valid_from:
                raise ValidationError(f"{label} ends {valid_to} before it starts {valid_from}")
        status = require_choice(
            _text(row, "status", default="active"), CURRENCY_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"{label} from {valid_from}", status, retired_at)
        values = (
            numerator,
            denominator,
            valid_to,
            optional_text(_text(row, "source"), field="source"),
            status,
            retired_at,
        )
        candidates = imp.conn.execute(
            "SELECT * FROM fx_rates WHERE from_currency_id = ? "
            "AND to_currency_id = ? AND valid_from = ? ORDER BY id",
            (int(from_currency["id"]), int(to_currency["id"]), valid_from),
        ).fetchall()
        existing_row = _pick_candidate(candidates, fields, values)
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            existing_row is not None
            and not identical
            and values[:4] != tuple(existing_row[field] for field in fields[:4])
        ):
            # A retired rate and its replacement share the key; a
            # different rate is a new row, not a rewrite of history.
            # The same rate with only its status progressed is the
            # same row retiring.
            existing_row = None
        existing = int(existing_row["id"]) if existing_row is not None else None
        for currency in (from_currency, to_currency):
            _guard_retired_currency(
                imp,
                currency,
                identical=identical,
                existing=existing,
                what="no new FX rates may name it",
            )
        if status == "active":
            clash = imp.conn.execute(
                "SELECT valid_from, valid_to FROM fx_rates "
                "WHERE from_currency_id = ? AND to_currency_id = ? "
                "AND status = 'active' AND valid_from <= ? "
                "AND (valid_to = '' OR valid_to >= ?) AND id <> ? LIMIT 1",
                (
                    int(from_currency["id"]),
                    int(to_currency["id"]),
                    valid_to or _OPEN_ENDED,
                    valid_from,
                    existing if existing is not None else -1,
                ),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"an active {label} already covers {clash['valid_from']} "
                    f"to {clash['valid_to'] or 'open-ended'}; retire it first"
                )
        _terminal_field_upsert(
            imp,
            "fx_rates",
            f"{from_currency['code']}->{to_currency['code']}@{valid_from}",
            existing_row,
            table="fx_rates",
            fields=fields,
            values=values,
            insert_prefix=("from_currency_id", "to_currency_id", "valid_from"),
            insert_suffix=("created_at",),
            insert_split=5,
            insert_values=(
                int(from_currency["id"]),
                int(to_currency["id"]),
                valid_from,
                *values[:5],
                _timestamp(row, "created_at"),
                values[5],
            ),
            label=f"{label} from {valid_from}",
            terminal_statuses=("retired",),
        )

    imp._each("fx_rates", rows, handle)


def _resolve_rate_card(imp: _Importer, row: dict[str, Any]) -> Any:
    """The rate card an assignment names, operationally.

    Rate cards carry no operator code, so customer, name, and the
    effective window identify one; a document naming a card that
    matches several is ambiguous and refused rather than guessed.
    """
    customer_code = _optional_code(row, "customer_code")
    name = require_text(_text(row, "rate_card_name"), field="rate card name")
    effective_from = parse_date(_text(row, "effective_from"), field="effective from").isoformat()
    effective_to = ""
    if _text(row, "effective_to").strip():
        effective_to = parse_date(_text(row, "effective_to"), field="effective to").isoformat()
    customer_id: int | None = None
    if customer_code:
        customer = _existing_row(imp.conn, "customers", "code", customer_code)
        if customer is None:
            raise NotFoundError("customer", customer_code)
        customer_id = int(customer["id"])
    candidates = imp.conn.execute(
        "SELECT * FROM rate_cards WHERE customer_id IS ? AND name = ? "
        "AND effective_from = ? AND effective_to = ? ORDER BY id",
        (customer_id, name, effective_from, effective_to),
    ).fetchall()
    label = f"{customer_code or 'default'}/{name} from {effective_from}"
    if not candidates:
        raise NotFoundError("rate card", label)
    if len(candidates) > 1:
        raise ConflictError(
            f"rate card {label} matches {len(candidates)} cards; "
            "the assignment cannot tell them apart"
        )
    return candidates[0]


def import_rate_card_currencies(imp: _Importer, rows: list[Any]) -> None:
    fields = ("currency_id", "assigned_at")

    def handle(row: dict[str, Any]) -> None:
        card = _resolve_rate_card(imp, row)
        currency = _currency_parent(imp, row, "currency_code")
        values = (int(currency["id"]), _timestamp(row, "assigned_at"))
        existing_row = imp.conn.execute(
            "SELECT * FROM rate_card_currencies WHERE rate_card_id = ?",
            (int(card["id"]),),
        ).fetchone()
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        _guard_retired_currency(
            imp,
            currency,
            identical=identical,
            existing=int(card["id"]) if existing_row is not None else None,
            what="no new assignments may name it",
        )
        # The assignment primary key is the rate card itself, so the
        # update cannot use the shared id-keyed upsert shape.
        imp.upsert(
            "rate_card_currencies",
            f"{card['name']}@{card['effective_from']}",
            int(card["id"]) if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO rate_card_currencies "
                "(rate_card_id, currency_id, assigned_at) VALUES (?, ?, ?)"
            ),
            insert_params=(int(card["id"]), *values),
            update_sql=(
                "UPDATE rate_card_currencies SET currency_id = ?, "
                "assigned_at = ? WHERE rate_card_id = ?"
            ),
            update_params=(*values, int(card["id"])),
        )

    imp._each("rate_card_currencies", rows, handle)


def import_invoice_currencies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "currency_code",
        "base_currency_code",
        "fx_rate_numerator",
        "fx_rate_denominator",
        "subtotal_base_cents",
        "tax_base_cents",
        "total_base_cents",
        "snapshotted_at",
    )

    def handle(row: dict[str, Any]) -> None:
        invoice_number = require_code(_text(row, "invoice_number"), field="invoice_number")
        invoice = _existing_row(imp.conn, "invoices", "number", invoice_number)
        if invoice is None:
            raise NotFoundError("invoice", invoice_number)
        currency = _currency_parent(imp, row, "currency_code")
        base = _currency_parent(imp, row, "base_currency_code")
        snapshotted_at = _opt_timestamp(row, "snapshotted_at")
        numerator = _opt_int(row, "fx_rate_numerator")
        denominator = _opt_int(row, "fx_rate_denominator")
        amounts = tuple(
            _opt_int(row, field)
            for field in ("subtotal_base_cents", "tax_base_cents", "total_base_cents")
        )
        label = f"invoice currency {invoice_number}"
        if snapshotted_at:
            if numerator is None or denominator is None or any(a is None for a in amounts):
                raise ValidationError(f"{label} is snapshotted but its figures are incomplete")
            require_positive_int(numerator, field="fx rate numerator")
            require_positive_int(denominator, field="fx rate denominator")
            if numerator > MAX_RATE_PART or denominator > MAX_RATE_PART:
                raise ValidationError(f"{label} FX rate parts are implausibly large")
            subtotal_base, tax_base, total_base = (int(a) for a in amounts)  # type: ignore[arg-type]
            if total_base != subtotal_base + tax_base:
                raise ValidationError(f"{label} base total {total_base} disagrees with its parts")
            for field, amount, base_amount in (
                ("subtotal", int(invoice["subtotal_cents"]), subtotal_base),
                ("tax", int(invoice["tax_cents"]), tax_base),
            ):
                if abs(amount) > MAX_AMOUNT_MINOR:
                    raise ValidationError(f"{label} {field} is implausibly large")
                converted = convert_minor(
                    amount,
                    rate_numerator=numerator,
                    rate_denominator=denominator,
                    from_minor_units=int(currency["minor_units"]),
                    to_minor_units=int(base["minor_units"]),
                )
                if converted != base_amount:
                    raise ValidationError(
                        f"{label} {field} base {base_amount} disagrees with "
                        f"the exact conversion {converted}"
                    )
            if str(invoice["status"]) == "draft":
                raise ValidationError(f"{label} is snapshotted but the invoice is a draft")
        elif (
            numerator is not None or denominator is not None or any(a is not None for a in amounts)
        ):
            raise ValidationError(f"{label} carries figures without a snapshot stamp")
        elif str(invoice["status"]) not in ("draft", "void"):
            raise ValidationError(f"{label} has no snapshot but the invoice is {invoice['status']}")
        values = (
            str(currency["code"]),
            str(base["code"]),
            numerator,
            denominator,
            *amounts,
            snapshotted_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM invoice_currencies WHERE invoice_id = ?",
            (int(invoice["id"]),),
        ).fetchone()
        # The record primary key is the invoice itself.
        imp.upsert(
            "invoice_currencies",
            invoice_number,
            int(invoice["id"]) if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO invoice_currencies (invoice_id, currency_code, "
                "base_currency_code, fx_rate_numerator, fx_rate_denominator, "
                "subtotal_base_cents, tax_base_cents, total_base_cents, "
                "snapshotted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(invoice["id"]), *values),
            update_sql=(
                "UPDATE invoice_currencies SET currency_code = ?, "
                "base_currency_code = ?, fx_rate_numerator = ?, "
                "fx_rate_denominator = ?, subtotal_base_cents = ?, "
                "tax_base_cents = ?, total_base_cents = ?, "
                "snapshotted_at = ? WHERE invoice_id = ?"
            ),
            update_params=(*values, int(invoice["id"])),
            before_update=lambda: _guard_snapshot_history(
                existing_row, label=label, fields=fields, values=values
            ),
        )

    imp._each("invoice_currencies", rows, handle)


def _guard_snapshot_history(
    existing_row: Any, *, label: str, fields: tuple[str, ...], values: tuple[Any, ...]
) -> None:
    """Only progression is a draft record gaining its snapshot."""
    if existing_row is None:  # upsert only updates existing rows
        raise StateError(f"{label} is recorded history; snapshot import cannot rewrite it")
    current = tuple(existing_row[field] for field in fields)
    if values == current:
        return
    if not current[-1] and values[:2] == current[:2] and values[-1]:
        return
    raise StateError(f"{label} is recorded history; snapshot import cannot rewrite it")
