"""Portal token and credit-note FX handlers (snapshot version 15).

Split out of :mod:`frostline.interchange_import_portal` at the
version seam so no module crosses the size cap; the security
contract is documented there. Tokens restore metadata only with
an unusable hash marker, the access log is consumed one-for-one
identical, usage counters set absolutely under ``update``, and
credit-note currency snapshots are frozen history.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any

from frostline.currency import (
    MAX_AMOUNT_MINOR,
    MAX_RATE_PART,
    _currency_code,
    convert_minor,
)
from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _existing_row,
    _guard_closed_customer,
    _history_guard,
    _int,
    _opt_timestamp,
    _pick_candidate,
    _required_timestamp,
    _resolve_code,
    _terminal_field_upsert,
    _text,
)
from frostline.portal_tokens_common import OUTCOMES, SCOPES, TOKEN_STATUSES
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_non_negative_int,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

# A restored token's hash: 64 characters to satisfy the column
# check, but carrying non-hex letters so it can never equal the
# SHA-256 hex digest verification computes, and derived from the
# token identity so re-imports converge on the same row. Doctor
# counts active tokens still carrying this prefix.
RESTORED_HASH_PREFIX = "snapshot-restored-"
_PREFIX = re.compile(r"flp_[A-Za-z0-9_-]{8}")
_TOKEN_LOOKALIKE = re.compile(r"flp_[A-Za-z0-9_-]{8,}")
_DENIAL_REASONS = (
    "unknown_token",
    "not_yet_valid",
    "revoked",
    "expired",
    "customer_closed",
    "scope_not_granted",
    "rate_limited",
)
_TOKEN_FIELDS = (
    "customer_id",
    "label",
    "token_prefix",
    "scopes",
    "status",
    "daily_limit",
    "expires_at",
    "last_used_at",
    "created_at",
    "created_by",
    "revoked_at",
    "revoked_by",
    "revoke_reason",
)


def _restored_hash(customer_code: str, token_prefix: str, created_at: str) -> str:
    identity = f"{customer_code}|{token_prefix}|{created_at}".encode()
    digest = hashlib.sha256(identity).hexdigest()
    return RESTORED_HASH_PREFIX + digest[: 64 - len(RESTORED_HASH_PREFIX)]


def _clean_free_text(row: dict[str, Any], field: str, *, max_length: int) -> str:
    cleaned = optional_text(_text(row, field), field=field, max_length=max_length)
    if _TOKEN_LOOKALIKE.search(cleaned):
        raise ValidationError(
            f"{field} carries what looks like a portal token; "
            "snapshots never carry credential material"
        )
    return cleaned


def _token_identity(row: dict[str, Any], prefix: str = "") -> tuple[str, str, str]:
    """The (customer, prefix, created) key naming one token."""
    customer_code = require_code(
        _text(row, f"{prefix}customer_code"), field=f"{prefix}customer_code"
    )
    token_prefix = _text(row, "token_prefix").strip()
    if _PREFIX.fullmatch(token_prefix) is None:
        raise ValidationError(
            f"token_prefix must be the identifying prefix like flp_AbCd1234, got {token_prefix!r}"
        )
    created_at = _required_timestamp(row, f"{prefix}created_at")
    return customer_code, token_prefix, created_at


def _find_token(imp: _Importer, identity: tuple[str, str, str]) -> Any:
    customer_code, token_prefix, created_at = identity
    return imp.conn.execute(
        "SELECT t.* FROM portal_tokens t "
        "JOIN customers c ON c.id = t.customer_id "
        "WHERE c.code = ? AND t.token_prefix = ? AND t.created_at = ? "
        "ORDER BY t.id",
        (customer_code, token_prefix, created_at),
    ).fetchall()


def _resolve_token(imp: _Importer, identity: tuple[str, str, str]) -> Any:
    candidates = _find_token(imp, identity)
    if not candidates:
        customer_code, token_prefix, created_at = identity
        raise NotFoundError("portal token", f"{customer_code}/{token_prefix}@{created_at}")
    return candidates[0]


def import_portal_tokens(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        for field in ("token", "token_hash"):
            if field in row:
                raise ValidationError(
                    f"portal token rows must not carry {field}; snapshots "
                    "restore token metadata only, never credential material"
                )
        customer_code, token_prefix, created_at = _token_identity(row)
        customer = _existing_row(imp.conn, "customers", "code", customer_code)
        if customer is None:
            raise NotFoundError("customer", customer_code)
        label = _clean_free_text(row, "label", max_length=120)
        scopes_raw = _text(row, "scopes").strip()
        scopes = tuple(sorted({part.strip() for part in scopes_raw.split(",") if part.strip()}))
        if not scopes or any(scope not in SCOPES for scope in scopes):
            raise ValidationError(
                f"scopes must be a comma-joined subset of {', '.join(SCOPES)}, got {scopes_raw!r}"
            )
        if ",".join(scopes) != scopes_raw:
            raise ValidationError(f"scopes must be sorted and deduplicated, got {scopes_raw!r}")
        status = require_choice(
            _text(row, "status", default="active"), TOKEN_STATUSES, field="status"
        )
        if "daily_limit" not in row:
            raise ValidationError(
                "daily_limit is required: the issuing admin states each "
                "portal token's daily cap; snapshots carry no default"
            )
        daily_limit = require_int_range(
            _int(row, "daily_limit"),
            field="daily_limit",
            minimum=1,
            maximum=1_000_000,
        )
        expires_at = _opt_timestamp(row, "expires_at")
        if expires_at and expires_at <= created_at:
            raise ValidationError(
                f"portal token {token_prefix} expires at {expires_at}, "
                f"not after its creation {created_at}; it would be born expired"
            )
        last_used_at = _opt_timestamp(row, "last_used_at")
        if last_used_at and last_used_at < created_at:
            raise ValidationError(
                f"portal token {token_prefix} was used at {last_used_at} "
                f"before it was created at {created_at}"
            )
        revoked_at = _opt_timestamp(row, "revoked_at")
        revoked_by = _text(row, "revoked_by").strip()
        revoke_reason = _clean_free_text(row, "revoke_reason", max_length=500)
        if status == "revoked" and not revoked_at:
            raise ValidationError(f"portal token {token_prefix} is revoked but has no revoked_at")
        if status == "active" and (revoked_at or revoked_by or revoke_reason):
            raise ValidationError(
                f"portal token {token_prefix} is active but carries revocation stamps"
            )
        if revoked_at and revoked_at < created_at:
            raise ValidationError(
                f"portal token {token_prefix} was revoked at {revoked_at} "
                f"before it was created at {created_at}"
            )
        values = (
            int(customer["id"]),
            label,
            token_prefix,
            ",".join(scopes),
            status,
            daily_limit,
            expires_at,
            last_used_at,
            created_at,
            actor_name(_text(row, "created_by", default="operator")),
            revoked_at,
            revoked_by,
            revoke_reason,
        )
        candidates = _find_token(imp, (customer_code, token_prefix, created_at))
        existing_row = _pick_candidate(candidates, _TOKEN_FIELDS, values)
        _guard_closed_customer(
            imp,
            customer=customer,
            customer_code=customer_code,
            existing_row=existing_row,
            fields=_TOKEN_FIELDS,
            values=values,
            message=(
                f"customer {customer_code} is closed; portal tokens "
                "cannot be issued or changed for it"
            ),
        )
        key = f"{customer_code}/{token_prefix}@{created_at}"
        # The hash is written only on insert, as the unusable
        # restored marker; an update never touches the stored
        # hash, so a live credential survives reconciliation.
        _terminal_field_upsert(
            imp,
            "portal_tokens",
            key,
            existing_row,
            (_TOKEN_FIELDS[1], *_TOKEN_FIELDS[3:8], *_TOKEN_FIELDS[9:]),
            (values[1], *values[3:8], *values[9:]),
            label=f"portal token {token_prefix}",
            terminal_statuses=("revoked",),
            guard_fields=_TOKEN_FIELDS,
            guard_values=values,
            insert_fields=(*_TOKEN_FIELDS[:3], "token_hash", *_TOKEN_FIELDS[3:]),
            insert_values=(
                values[0],
                values[1],
                values[2],
                _restored_hash(customer_code, token_prefix, created_at),
                *values[3:],
            ),
        )

    imp._each("portal_tokens", rows, handle)


def import_portal_access_log(imp: _Importer, rows: list[Any]) -> None:
    # Existing attempts are read once, before any insert, and
    # consumed one-for-one identical: the log legitimately holds
    # repeated identical attempts, and rows this import inserts
    # must not satisfy later rows in the same document.
    existing: dict[tuple[Any, ...], int] = {}
    for log_row in imp.conn.execute(
        "SELECT token_id, customer_id, scope, resource, outcome, "
        "reason, accessed_at FROM portal_access_log"
    ):
        key = tuple(
            log_row[field]
            for field in (
                "token_id",
                "customer_id",
                "scope",
                "resource",
                "outcome",
                "reason",
                "accessed_at",
            )
        )
        existing[key] = existing.get(key, 0) + 1

    def handle(row: dict[str, Any]) -> None:
        token_prefix = _text(row, "token_prefix").strip()
        if token_prefix:
            token = _resolve_token(imp, _token_identity(row, prefix="token_"))
            token_id: int | None = int(token["id"])
        else:
            if _text(row, "token_customer_code").strip() or _text(row, "token_created_at").strip():
                raise ValidationError(
                    "portal access log row names a token customer or "
                    "creation stamp without a token prefix"
                )
            token_id = None
        customer_code = _text(row, "customer_code").strip()
        customer_id = (
            _resolve_code(
                imp.conn,
                "customers",
                "customer",
                require_code(customer_code, field="customer_code"),
            )
            if customer_code
            else None
        )
        scope = require_choice(_text(row, "scope"), SCOPES, field="scope")
        resource = _clean_free_text(row, "resource", max_length=200)
        outcome = require_choice(_text(row, "outcome"), OUTCOMES, field="outcome")
        reason = _text(row, "reason").strip()
        if outcome == "granted" and reason:
            raise ValidationError("a granted portal access attempt carries no denial reason")
        if outcome == "denied" and reason not in _DENIAL_REASONS:
            raise ValidationError(
                f"denied portal access reason must be one of "
                f"{', '.join(_DENIAL_REASONS)}, got {reason!r}"
            )
        if token_id is None and reason != "unknown_token":
            raise ValidationError(
                "a portal access attempt with no token can only be an unknown_token denial"
            )
        accessed_at = _required_timestamp(row, "accessed_at")
        values = (token_id, customer_id, scope, resource, outcome, reason, accessed_at)
        if existing.get(values, 0):
            existing[values] -= 1
            if imp.conflict("portal_access_log", f"{accessed_at}/{scope}/{outcome}") == "update":
                imp.counts["portal_access_log"]["updated"] += 1
            return
        imp.conn.execute(
            "INSERT INTO portal_access_log (token_id, customer_id, "
            "scope, resource, outcome, reason, accessed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        imp.counts["portal_access_log"]["created"] += 1

    imp._each("portal_access_log", rows, handle)


def import_portal_token_usage(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        identity = _token_identity(row, prefix="token_")
        token = _resolve_token(imp, identity)
        usage_date = _date(row, "usage_date")
        request_count = require_non_negative_int(_int(row, "request_count"), field="request_count")
        existing_row = imp.conn.execute(
            "SELECT * FROM portal_token_usage WHERE token_id = ? AND usage_date = ?",
            (int(token["id"]), usage_date),
        ).fetchone()
        imp.upsert(
            "portal_token_usage",
            f"{identity[0]}/{identity[1]}@{usage_date}",
            int(token["id"]) if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO portal_token_usage (token_id, "
                "usage_date, request_count) VALUES (?, ?, ?)"
            ),
            insert_params=(int(token["id"]), usage_date, request_count),
            update_sql=(
                "UPDATE portal_token_usage SET request_count = ? "
                "WHERE token_id = ? AND usage_date = ?"
            ),
            update_params=(request_count, int(token["id"]), usage_date),
        )

    imp._each("portal_token_usage", rows, handle)


def import_credit_note_currencies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "currency_code",
        "base_currency_code",
        "fx_rate_numerator",
        "fx_rate_denominator",
        "amount_base_cents",
        "snapshotted_at",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "credit_note_number"), field="credit_note_number")
        note = _existing_row(imp.conn, "credit_notes", "number", number)
        if note is None:
            raise NotFoundError("credit note", number)
        label = f"credit note currency {number}"
        currencies = {}
        for field in ("currency_code", "base_currency_code"):
            code = _currency_code(_text(row, field), field=field.replace("_", " "))
            currency = _existing_row(imp.conn, "currencies", "code", code)
            if currency is None:
                raise NotFoundError("currency", code)
            currencies[field] = currency
        numerator = require_positive_int(_int(row, "fx_rate_numerator"), field="fx rate numerator")
        denominator = require_positive_int(
            _int(row, "fx_rate_denominator"), field="fx rate denominator"
        )
        if numerator > MAX_RATE_PART or denominator > MAX_RATE_PART:
            raise ValidationError(f"{label} FX rate parts are implausibly large")
        amount = int(note["amount_cents"])
        if abs(amount) > MAX_AMOUNT_MINOR:
            raise ValidationError(f"{label} amount is implausibly large")
        amount_base = _int(row, "amount_base_cents")
        converted = convert_minor(
            amount,
            rate_numerator=numerator,
            rate_denominator=denominator,
            from_minor_units=int(currencies["currency_code"]["minor_units"]),
            to_minor_units=int(currencies["base_currency_code"]["minor_units"]),
        )
        if converted != amount_base:
            raise ValidationError(
                f"{label} base amount {amount_base} disagrees with the exact conversion {converted}"
            )
        values = (
            str(currencies["currency_code"]["code"]),
            str(currencies["base_currency_code"]["code"]),
            numerator,
            denominator,
            amount_base,
            _required_timestamp(row, "snapshotted_at"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM credit_note_currencies WHERE credit_note_id = ?",
            (int(note["id"]),),
        ).fetchone()
        imp.upsert(
            "credit_note_currencies",
            number,
            int(note["id"]) if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO credit_note_currencies (credit_note_id, "
                "currency_code, base_currency_code, "
                "fx_rate_numerator, fx_rate_denominator, "
                "amount_base_cents, snapshotted_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(note["id"]), *values),
            update_sql=(
                "UPDATE credit_note_currencies SET currency_code = ?, "
                "base_currency_code = ?, fx_rate_numerator = ?, "
                "fx_rate_denominator = ?, amount_base_cents = ?, "
                "snapshotted_at = ? WHERE credit_note_id = ?"
            ),
            update_params=(*values, int(note["id"])),
            before_update=_history_guard(existing_row, label=label, fields=fields, values=values),
        )

    imp._each("credit_note_currencies", rows, handle)
