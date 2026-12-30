"""Contract handlers for snapshot import (format versions 7 and 9).

Contracts are keyed by number, tiers by contract and threshold. An
expired or cancelled contract is terminal: an identical re-import
converges, any rewrite is refused, and tiers cannot be added or
changed under a pre-existing non-draft contract, exactly as the
service allows tier edits on drafts only (restoring finished
history into a fresh database still works, because the contract
arrives in the same document).

Validation mirrors the contract service: draft and active windows
for one customer never overlap, a renewal starts after its source
window ends for the same customer, status and lifecycle stamps
agree, and a tier overrides at least one rate.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from typing import TYPE_CHECKING, Any

from frostline.contracts_common import CONTRACT_STATUSES, RATE_FIELDS
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.interchange_import_billing import (
    _BILLING_LINK_TAIL,
    _billed_tail,
    _import_billing_link,
    _link_invoice,
    _require_charge_line,
)
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_row,
    _field_upsert,
    _guard_child,
    _int,
    _opt_int,
    _opt_timestamp,
    _parent_row,
    _resolve_code,
    _text,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.timeutil import normalize_ts, parse_date
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL = ("expired", "cancelled")


def import_customer_contracts(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "customer_id",
        "status",
        "valid_from",
        "valid_to",
        "committed_units_per_month",
        "shortfall_fee_bps",
        "sla_reference",
        "note",
        "renewed_from_id",
        "created_by",
        "activated_at",
        "terminated_at",
        "termination_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="contract number")
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        status = require_choice(
            _text(row, "status", default="draft"), CONTRACT_STATUSES, field="status"
        )
        valid_from = parse_date(_text(row, "valid_from"), field="valid from").isoformat()
        valid_to = parse_date(_text(row, "valid_to"), field="valid to").isoformat()
        if valid_to < valid_from:
            raise ValidationError(f"contract {number} ends {valid_to} before it starts")
        stamps = {
            "activated_at": _opt_timestamp(row, "activated_at"),
            "terminated_at": _opt_timestamp(row, "terminated_at"),
        }
        _check_stamps(
            f"contract {number}",
            status,
            stamps,
            {"terminated_at": ("cancelled",)},
        )
        if status == "draft" and stamps["activated_at"]:
            raise ValidationError(f"contract {number} is draft but carries an activated_at")
        if status in ("active", "expired") and not stamps["activated_at"]:
            raise ValidationError(f"contract {number} is {status} but has no activated_at")
        reason = optional_text(_text(row, "termination_reason"), field="termination reason")
        if status == "cancelled" and not reason:
            raise ValidationError(f"contract {number} is cancelled but carries no reason")
        if status != "cancelled" and reason:
            raise ValidationError(f"contract {number} is {status} but carries a reason")
        fee_bps = require_non_negative_int(_int(row, "shortfall_fee_bps"), field="shortfall fee")
        if fee_bps > 10000:
            raise ValidationError(f"contract {number} shortfall fee exceeds 10000 bps")
        renewed_from_id: int | None = None
        renewed_from = _text(row, "renewed_from_number").strip()
        if renewed_from:
            source_number = require_code(renewed_from, field="renewed_from_number")
            if source_number == number:
                raise ValidationError(f"contract {number} cannot renew itself")
            source = _parent_row(
                imp.conn, "customer_contracts", "number", source_number, "contract"
            )
            if int(source["customer_id"]) != customer_id:
                raise ValidationError(
                    f"contract {number} renews {source_number}, which belongs to another customer"
                )
            if valid_from <= str(source["valid_to"]):
                raise ValidationError(
                    f"contract {number} starts {valid_from}, before its "
                    f"source {source_number} ends {source['valid_to']}"
                )
            renewed_from_id = int(source["id"])
        values = (
            customer_id,
            status,
            valid_from,
            valid_to,
            require_non_negative_int(
                _int(row, "committed_units_per_month"), field="committed units"
            ),
            fee_bps,
            optional_text(_text(row, "sla_reference"), field="SLA reference", max_length=100),
            optional_text(_text(row, "note"), field="note"),
            renewed_from_id,
            actor_name(_text(row, "created_by", default="operator")),
            stamps["activated_at"],
            stamps["terminated_at"],
            reason,
        )
        existing_row = _existing_row(imp.conn, "customer_contracts", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if status in ("draft", "active"):
            clash = imp.conn.execute(
                "SELECT number FROM customer_contracts WHERE customer_id = ? "
                "AND status IN ('draft', 'active') AND valid_from <= ? "
                "AND valid_to >= ? AND id <> ? LIMIT 1",
                (customer_id, valid_to, valid_from, existing if existing is not None else -1),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"contract {number} window overlaps {clash['number']} "
                    f"for customer {customer_code}"
                )
        numbered_upsert(
            imp,
            "customer_contracts",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"contract {number}",
            terminal_statuses=_TERMINAL,
            guard_stamps=False,
        )

    imp._each("customer_contracts", rows, handle)


def import_contract_tiers(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "contract_number"), field="contract_number")
        contract = _existing_row(imp.conn, "customer_contracts", "number", number)
        if contract is None:
            raise NotFoundError("contract", number)
        threshold = require_positive_int(_int(row, "min_unit_days"), field="tier threshold")
        rates: list[int | None] = []
        for field in RATE_FIELDS:
            rate = _opt_int(row, field)
            rates.append(
                require_non_negative_int(rate, field=field.replace("_", " "))
                if rate is not None
                else None
            )
        if all(rate is None for rate in rates):
            raise ValidationError(f"tier {number}@{threshold} overrides no rate")
        values = tuple(rates)
        existing_row = imp.conn.execute(
            "SELECT * FROM contract_tiers WHERE contract_id = ? AND min_unit_days = ?",
            (int(contract["id"]), threshold),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_child(
            imp,
            parent_entity="customer_contracts",
            parent_key=number,
            parent_status=str(contract["status"]),
            terminal_statuses=("active", "expired", "cancelled"),
            label=f"contract {number} is {contract['status']}",
            existing_row=existing_row,
            fields=RATE_FIELDS,
            incoming=values,
        )
        _field_upsert(
            imp,
            "contract_tiers",
            f"{number}@{threshold}",
            existing,
            table="contract_tiers",
            fields=RATE_FIELDS,
            values=values,
            insert_prefix=("contract_id", "min_unit_days"),
            insert_values=(int(contract["id"]), threshold, *values),
        )

    imp._each("contract_tiers", rows, handle)


def import_contract_shortfall_billing(imp: _Importer, rows: list[Any]) -> None:
    """Shortfall links keyed by contract and month (version 9).

    Invoices are not snapshot entities, so a link imports only
    when its invoice already exists for the contract's customer
    and carries the matching ``shortfall`` line at the exact
    charge. The fee itself is not re-derived: actual unit-days
    come from the movement ledger, which snapshots do not carry,
    so the link's recorded snapshot is judged on its own
    arithmetic -- charge is the exact half-up fee its shortfall,
    rate, and basis points produce, at the contract's own fee
    rate, for a month the contract covered and that had settled
    before the link was billed. A link is history: an identical
    re-import converges, an active link may gain its release,
    and a second active link is refused typed instead of hitting
    the partial unique index.
    """
    fields = ("shortfall_unit_days", "storage_rate_cents", "fee_bps", *_BILLING_LINK_TAIL)

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "contract_number"), field="contract_number")
        contract = _parent_row(imp.conn, "customer_contracts", "number", number, "contract")
        month = _text(row, "month").strip()
        invoice, invoice_number, values = _shortfall_values(
            imp, row, contract=contract, number=number, month=month
        )
        _import_billing_link(
            imp,
            table="contract_shortfall_billing",
            key=f"{number}/{month}",
            fields=fields,
            values=values,
            insert_prefix=("contract_id", "month", "invoice_id"),
            prefix_values=(int(contract["id"]), month, int(invoice["id"])),
            existing_where="contract_id = ? AND month = ? AND invoice_id = ?",
            existing_params=(int(contract["id"]), month, int(invoice["id"])),
            active_where="b.contract_id = ? AND b.month = ?",
            active_params=(int(contract["id"]), month, int(invoice["id"])),
            conflict_phrase=(
                f"contract {number} {month} already holds an active shortfall billing link"
            ),
            history_label=(
                f"shortfall billing link for contract {number} {month} on invoice {invoice_number}"
            ),
        )

    imp._each("contract_shortfall_billing", rows, handle)


def _month_start(month: str) -> date:
    """The first day of a ``YYYY-MM`` month label, typed on abuse."""
    parts = month.split("-")
    if len(parts) != 2 or len(parts[0]) != 4 or len(parts[1]) != 2:
        raise ValidationError(f"month must be YYYY-MM, got {month!r}")
    return parse_date(f"{month}-01", field="month")


def _shortfall_values(
    imp: _Importer, row: dict[str, Any], *, contract: Any, number: str, month: str
) -> tuple[Any, str, tuple[Any, ...]]:
    """The link's invoice and validated values, judged arithmetically."""
    month_start = _month_start(month)
    invoice, invoice_number = _link_invoice(
        imp,
        row,
        customer_id=int(contract["customer_id"]),
        owner_phrase=f"the customer of contract {number}",
    )
    if str(contract["status"]) == "draft":
        raise ValidationError(f"contract {number} is a draft; its shortfall was never billable")
    valid_from = parse_date(str(contract["valid_from"]), field="valid from")
    valid_to = parse_date(str(contract["valid_to"]), field="valid to")
    month_end = month_start.replace(day=monthrange(month_start.year, month_start.month)[1])
    window_end = min(month_end, valid_to)
    if window_end < max(month_start, valid_from):
        raise ValidationError(
            f"month {month} does not overlap contract {number} "
            f"({contract['valid_from']} to {contract['valid_to']})"
        )
    shortfall = require_positive_int(_int(row, "shortfall_unit_days"), field="shortfall unit-days")
    rate = require_non_negative_int(_int(row, "storage_rate_cents"), field="storage rate")
    fee_bps = require_positive_int(_int(row, "fee_bps"), field="fee bps")
    if fee_bps > 10000:
        raise ValidationError(f"shortfall link {number}/{month} fee exceeds 10000 bps")
    if fee_bps != int(contract["shortfall_fee_bps"]):
        raise ValidationError(
            f"shortfall link {number}/{month} fee {fee_bps} bps disagrees "
            f"with the contract's {contract['shortfall_fee_bps']} bps"
        )
    charge = require_positive_int(_int(row, "charge_cents"), field="charge_cents")
    derived = (shortfall * rate * fee_bps + 5000) // 10000
    if charge != derived:
        raise ValidationError(
            f"shortfall link {number}/{month} charge {charge} disagrees "
            f"with the exact fee {derived}"
        )
    billed_at = normalize_ts(_text(row, "billed_at"), field="billed_at")
    if billed_at[:10] <= window_end.isoformat():
        raise ValidationError(
            f"shortfall link {number}/{month} was billed {billed_at} "
            f"before its month settled {window_end.isoformat()}"
        )
    _require_charge_line(
        imp,
        invoice_id=int(invoice["id"]),
        invoice_number=invoice_number,
        kind="shortfall",
        charge=charge,
        owner_phrase=f"contract {number} {month}",
    )
    return (
        invoice,
        invoice_number,
        (shortfall, rate, fee_bps, charge, *_billed_tail(row, billed_at=billed_at)),
    )
