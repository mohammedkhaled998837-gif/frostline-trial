"""Webhook handlers for snapshot import (version 16).

Subscriptions are keyed by their unique name. The signing secret
is credential material, so a snapshot carries metadata only: no
hash is exported, a row that tries to smuggle a secret (``secret``
/ ``secret_hash``, or a secret lookalike in free text) is refused,
and a restored subscription is inserted **paused** with a
deterministic unusable secret marker. Its record, endpoint,
prefixes, and delivery history restore exactly, but the operator
must rotate the secret and resume it before deliveries can be
signed; ``doctor`` warns while a subscription carries the marker.
Updating an existing subscription never touches a real stored
hash, so reconciling against the live database cannot kill a
working secret, and a marker subscription stays paused however
the snapshot describes it. Deliveries are keyed by subscription
and exact payload, attempts by delivery and attempt number; a
delivered delivery is terminal identical-only history.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _opt_int,
    _opt_timestamp,
    _pick_candidate,
    _required_timestamp,
    _text,
)
from frostline.interchange_import_webhooks_coherence import touched_deliveries
from frostline.validation import optional_text, require_choice, require_int_range, require_text
from frostline.webhooks_common import (
    DELIVERY_STATUSES,
    MAX_ATTEMPTS,
    SUBSCRIPTION_STATUSES,
    clean_event_type,
    clean_prefixes,
    clean_url,
    payload_bytes,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_SECRET_LOOKALIKE = re.compile(r"whsec_[A-Za-z0-9_-]{8,}")
_FINGERPRINT = re.compile(r"[0-9a-f]{12}")
_OUTCOMES = ("delivered", "failed")
_DELIVERY_FIELDS = (
    "subscription_id",
    "event_type",
    "entity",
    "entity_id",
    "payload",
    "status",
    "attempt_count",
    "next_attempt_at",
    "last_attempt_at",
    "last_status_code",
    "last_error",
    "created_at",
    "delivered_at",
)
_ATTEMPT_KEY_FIELDS = (
    "subscription_id",
    "payload",
    "attempt_no",
    "outcome",
    "status_code",
    "error",
    "attempted_at",
)


def restored_secret_hash(name: str, secret_prefix: str, created_at: str) -> str:
    """The unusable secret marker a restored subscription carries.

    Deterministic in the subscription identity so re-imports
    converge and ``doctor`` can recognise it, and a valid hex
    digest so signing never crashes on it: deliveries signed
    under the marker simply fail verification at the receiver.
    Derived from public metadata, never from the real secret.
    """
    identity = f"frostline-snapshot-restored\0{name.lower()}\0{secret_prefix}\0{created_at}"
    return hashlib.sha256(identity.encode()).hexdigest()


def _clean_free_text(row: dict[str, Any], field: str, *, max_length: int) -> str:
    cleaned = optional_text(_text(row, field), field=field, max_length=max_length)
    if _SECRET_LOOKALIKE.search(cleaned):
        raise ValidationError(
            f"{field} carries what looks like a webhook secret; "
            "snapshots never carry credential material"
        )
    return cleaned


def _subscription(imp: _Importer, name: str) -> Any:
    return imp.conn.execute(
        "SELECT * FROM webhook_subscriptions WHERE name = ? COLLATE NOCASE",
        (name,),
    ).fetchone()


def _named_subscription(imp: _Importer, row: dict[str, Any]) -> tuple[str, Any]:
    name = require_text(_text(row, "subscription_name"), field="subscription_name", max_length=120)
    subscription = _subscription(imp, name)
    if subscription is None:
        raise NotFoundError("webhook subscription", name)
    return name, subscription


def import_webhook_subscriptions(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        for field in ("secret", "secret_hash"):
            if field in row:
                raise ValidationError(
                    f"webhook subscription rows must not carry {field}; snapshots "
                    "restore subscription metadata only, never credential material"
                )
        raw_name = _text(row, "name")
        name = require_text(raw_name, field="name", max_length=120)
        if raw_name != name:
            raise ValidationError(f"webhook subscription name {raw_name!r} is not canonical")
        if _SECRET_LOOKALIKE.search(name):
            raise ValidationError(
                "name carries what looks like a webhook secret; "
                "snapshots never carry credential material"
            )
        url = clean_url(_text(row, "url"))
        if _text(row, "url") != url:
            raise ValidationError(f"webhook subscription {name} url is not canonical")
        prefixes_raw = _text(row, "event_prefixes").strip()
        prefixes = clean_prefixes([part for part in prefixes_raw.split(",") if part.strip()])
        if ",".join(prefixes) != prefixes_raw:
            raise ValidationError(
                f"event_prefixes must be sorted and deduplicated, got {prefixes_raw!r}"
            )
        secret_prefix = _text(row, "secret_prefix").strip()
        if _FINGERPRINT.fullmatch(secret_prefix) is None:
            raise ValidationError(
                f"secret_prefix must be the 12-digit secret fingerprint, got {secret_prefix!r}"
            )
        status = require_choice(
            _text(row, "status", default="active"), SUBSCRIPTION_STATUSES, field="status"
        )
        created_at = _required_timestamp(row, "created_at")
        updated_at = _required_timestamp(row, "updated_at")
        if updated_at < created_at:
            raise ValidationError(
                f"webhook subscription {name} was updated at {updated_at} "
                f"before it was created at {created_at}"
            )
        values = (
            name,
            url,
            secret_prefix,
            ",".join(prefixes),
            status,
            created_at,
            _clean_free_text(row, "created_by", max_length=80),
            updated_at,
            _clean_free_text(row, "updated_by", max_length=80),
        )
        existing_row = _subscription(imp, name)
        existing = int(existing_row["id"]) if existing_row is not None else None
        # A restored subscription starts paused under the marker;
        # an existing marker stays paused, a real secret is never
        # touched and the snapshot status reconciles normally.
        marker = restored_secret_hash(name, secret_prefix, created_at)
        if existing_row is not None and str(existing_row["secret_hash"]) == restored_secret_hash(
            str(existing_row["name"]),
            str(existing_row["secret_prefix"]),
            str(existing_row["created_at"]),
        ):
            update_prefix, update_hash, update_status = secret_prefix, marker, "paused"
        elif existing_row is not None:
            update_prefix = str(existing_row["secret_prefix"])
            update_hash = str(existing_row["secret_hash"])
            update_status = status
        else:
            update_prefix, update_hash, update_status = secret_prefix, marker, "paused"
        imp.upsert(
            "webhook_subscriptions",
            name,
            existing,
            insert_sql=(
                "INSERT INTO webhook_subscriptions (name, url, "
                "secret_prefix, secret_hash, event_prefixes, status, "
                "created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, 'paused', ?, ?, ?, ?)"
            ),
            insert_params=(
                values[0],
                values[1],
                values[2],
                marker,
                values[3],
                values[5],
                values[6],
                values[7],
                values[8],
            ),
            update_sql=(
                "UPDATE webhook_subscriptions SET name = ?, url = ?, "
                "secret_prefix = ?, secret_hash = ?, "
                "event_prefixes = ?, status = ?, created_at = ?, "
                "created_by = ?, updated_at = ?, updated_by = ? "
                "WHERE id = ?"
            ),
            update_params=(
                values[0],
                values[1],
                update_prefix,
                update_hash,
                values[3],
                update_status,
                values[5],
                values[6],
                values[7],
                values[8],
                existing,
            ),
        )

    imp._each("webhook_subscriptions", rows, handle)


def _clean_payload(row: dict[str, Any], event_type: str, entity: str, entity_id: str) -> str:
    payload = _text(row, "payload")
    if _SECRET_LOOKALIKE.search(payload):
        raise ValidationError(
            "payload carries what looks like a webhook secret; "
            "snapshots never carry credential material"
        )
    try:
        parsed = json.loads(payload)
    except ValueError:
        raise ValidationError("webhook delivery payload is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise ValidationError("webhook delivery payload must be a JSON object")
    if payload_bytes(parsed).decode("utf-8") != payload:
        raise ValidationError("webhook delivery payload is not canonical JSON")
    if parsed.get("type") != event_type:
        raise ValidationError(
            f"webhook delivery payload type {parsed.get('type')!r} "
            f"disagrees with event_type {event_type!r}"
        )
    if str(parsed.get("entity", "")) != entity or str(parsed.get("entity_id", "")) != entity_id:
        raise ValidationError("webhook delivery payload entity disagrees with its columns")
    return payload


def _delivery_candidates(imp: _Importer, subscription_id: int, payload: str) -> list[Any]:
    return imp.conn.execute(
        "SELECT * FROM webhook_deliveries WHERE subscription_id = ? AND payload = ? ORDER BY id",
        (subscription_id, payload),
    ).fetchall()


def _status_code(row: dict[str, Any], field: str) -> int | None:
    code = _opt_int(row, field)
    if code is not None and not 100 <= code <= 599:
        raise ValidationError(f"{field} must be an HTTP status, got {code}")
    return code


def _delivery_values(
    row: dict[str, Any], subscription_name: str, subscription_id: int
) -> tuple[tuple[Any, ...], str]:
    """Validate one delivery row into column values and its label."""
    event_type = clean_event_type(_text(row, "event_type"))
    if _text(row, "event_type") != event_type:
        raise ValidationError(f"event_type {event_type!r} is not canonical")
    entity = _clean_free_text(row, "entity", max_length=200)
    entity_id = _clean_free_text(row, "entity_id", max_length=200)
    payload = _clean_payload(row, event_type, entity, entity_id)
    status = require_choice(_text(row, "status"), DELIVERY_STATUSES, field="status")
    attempt_count = require_int_range(
        _int(row, "attempt_count"), field="attempt_count", minimum=0, maximum=MAX_ATTEMPTS
    )
    next_attempt_at = _opt_timestamp(row, "next_attempt_at")
    last_attempt_at = _opt_timestamp(row, "last_attempt_at")
    last_status_code = _status_code(row, "last_status_code")
    last_error = _clean_free_text(row, "last_error", max_length=500)
    created_at = _required_timestamp(row, "created_at")
    delivered_at = _opt_timestamp(row, "delivered_at")
    label = f"webhook delivery {subscription_name}/{event_type}@{created_at}"
    if status == "delivered" and not delivered_at:
        raise ValidationError(f"{label} is delivered but has no delivered_at")
    if status != "delivered" and delivered_at:
        raise ValidationError(f"{label} is {status} but carries a delivered_at")
    if status != "pending" and next_attempt_at:
        raise ValidationError(f"{label} is {status} but is still scheduled")
    if status == "failed" and attempt_count != MAX_ATTEMPTS:
        raise ValidationError(
            f"{label} is failed after {attempt_count} attempt(s); the budget is {MAX_ATTEMPTS}"
        )
    if status == "pending" and attempt_count >= MAX_ATTEMPTS:
        raise ValidationError(f"{label} is pending with its attempt budget spent")
    if status == "delivered" and (
        last_error or last_status_code is None or not 200 <= last_status_code < 300
    ):
        raise ValidationError(f"{label} is delivered but its last attempt disagrees")
    for field, stamp in (
        ("next_attempt_at", next_attempt_at),
        ("last_attempt_at", last_attempt_at),
        ("delivered_at", delivered_at),
    ):
        if stamp and stamp < created_at:
            raise ValidationError(f"{label} {field} {stamp} predates its creation")
    if next_attempt_at and not last_attempt_at:
        raise ValidationError(f"{label} is scheduled but was never attempted")
    values = (
        subscription_id,
        event_type,
        entity,
        entity_id,
        payload,
        status,
        attempt_count,
        next_attempt_at,
        last_attempt_at,
        last_status_code,
        last_error,
        created_at,
        delivered_at,
    )
    return values, label


def import_webhook_deliveries(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        subscription_name, subscription = _named_subscription(imp, row)
        subscription_id = int(subscription["id"])
        values, label = _delivery_values(row, subscription_name, subscription_id)
        payload = str(values[4])
        candidates = [
            candidate
            for candidate in _delivery_candidates(imp, subscription_id, payload)
            if str(candidate["created_at"]) == values[11]
            and str(candidate["event_type"]) == values[1]
            and str(candidate["entity"]) == values[2]
            and str(candidate["entity_id"]) == values[3]
        ]
        existing_row = _pick_candidate(candidates, _DELIVERY_FIELDS, values)
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in _DELIVERY_FIELDS
        )
        if existing_row is not None and not identical and len(candidates) > 1:
            # Several deliveries share this payload and none is the
            # incoming state; insert rather than guess.
            existing_row = None
        existing = int(existing_row["id"]) if existing_row is not None else None

        def guard_terminal() -> None:
            if (
                existing_row is not None
                and not identical
                and str(existing_row["status"]) == "delivered"
            ):
                raise StateError(
                    f"{label} is delivered; snapshot import cannot modify or reopen it"
                )
            if existing is not None and not identical:
                touched_deliveries(imp).add(existing)

        imp.upsert(
            "webhook_deliveries",
            f"{subscription_name}|{payload}",
            existing,
            insert_sql=(
                "INSERT INTO webhook_deliveries (subscription_id, "
                "event_type, entity, entity_id, payload, status, "
                "attempt_count, next_attempt_at, last_attempt_at, "
                "last_status_code, last_error, created_at, "
                "delivered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE webhook_deliveries SET status = ?, "
                "attempt_count = ?, next_attempt_at = ?, "
                "last_attempt_at = ?, last_status_code = ?, "
                "last_error = ?, delivered_at = ? WHERE id = ?"
            ),
            update_params=(*values[5:11], values[12], existing),
            before_update=guard_terminal,
        )
        if existing is None:
            created = imp.conn.execute(
                "SELECT MAX(id) AS id FROM webhook_deliveries "
                "WHERE subscription_id = ? AND payload = ?",
                (subscription_id, payload),
            ).fetchone()
            touched_deliveries(imp).add(int(created["id"]))

    imp._each("webhook_deliveries", rows, handle)


def _attempt_values(row: dict[str, Any]) -> tuple[int, str, int | None, str, str]:
    """Validate one attempt row's own fields."""
    attempt_no = require_int_range(
        _int(row, "attempt_no"), field="attempt_no", minimum=1, maximum=10_000
    )
    outcome = require_choice(_text(row, "outcome"), _OUTCOMES, field="outcome")
    status_code = _status_code(row, "status_code")
    error = _clean_free_text(row, "error", max_length=500)
    attempted_at = _required_timestamp(row, "attempted_at")
    if outcome == "delivered" and (error or status_code is None or not 200 <= status_code < 300):
        raise ValidationError("a delivered webhook attempt carries a 2xx status, no error")
    if outcome == "failed" and status_code is not None and 200 <= status_code < 300:
        raise ValidationError("a failed webhook attempt cannot carry a 2xx status")
    if outcome == "failed" and not error and status_code is None:
        raise ValidationError("a failed webhook attempt carries an error or a status")
    return attempt_no, outcome, status_code, error, attempted_at


def import_webhook_delivery_attempts(imp: _Importer, rows: list[Any]) -> None:
    # Existing attempts are read once, before any insert, and
    # consumed one-for-one identical, so rows this import inserts
    # cannot satisfy later rows in the same document.
    existing: dict[tuple[Any, ...], int] = {}
    for attempt in imp.conn.execute(
        "SELECT d.subscription_id, d.payload, a.attempt_no, "
        "a.outcome, a.status_code, a.error, a.attempted_at "
        "FROM webhook_delivery_attempts a "
        "JOIN webhook_deliveries d ON d.id = a.delivery_id"
    ):
        key = tuple(attempt[field] for field in _ATTEMPT_KEY_FIELDS)
        existing[key] = existing.get(key, 0) + 1

    def handle(row: dict[str, Any]) -> None:
        subscription_name, subscription = _named_subscription(imp, row)
        subscription_id = int(subscription["id"])
        event_type = clean_event_type(_text(row, "delivery_event_type"))
        payload = _text(row, "delivery_payload")
        try:
            parsed = json.loads(payload)
        except ValueError:
            raise ValidationError("webhook delivery payload is not valid JSON") from None
        if not isinstance(parsed, dict) or parsed.get("type") != event_type:
            raise ValidationError(
                "webhook attempt delivery payload disagrees with delivery_event_type"
            )
        candidates = _delivery_candidates(imp, subscription_id, payload)
        if not candidates:
            raise NotFoundError("webhook delivery", f"{subscription_name}/{event_type} payload")
        attempt_no, outcome, status_code, error, attempted_at = _attempt_values(row)
        key = (subscription_id, payload, attempt_no, outcome, status_code, error, attempted_at)
        if existing.get(key, 0):
            existing[key] -= 1
            if (
                imp.conflict(
                    "webhook_delivery_attempts",
                    f"{subscription_name}/{event_type}#{attempt_no}",
                )
                == "update"
            ):
                imp.counts["webhook_delivery_attempts"]["updated"] += 1
            return
        touched = touched_deliveries(imp)
        ordered = sorted(
            candidates,
            key=lambda c: (
                int(c["id"]) not in touched,
                str(c["status"]) == "delivered",
                int(c["id"]),
            ),
        )
        for candidate in ordered:
            if str(candidate["status"]) == "delivered" and int(candidate["id"]) not in touched:
                continue
            clash = imp.conn.execute(
                "SELECT 1 FROM webhook_delivery_attempts WHERE delivery_id = ? AND attempt_no = ?",
                (int(candidate["id"]), attempt_no),
            ).fetchone()
            if clash is not None:
                continue
            imp.conn.execute(
                "INSERT INTO webhook_delivery_attempts (delivery_id, "
                "attempt_no, outcome, status_code, error, "
                "attempted_at) VALUES (?, ?, ?, ?, ?, ?)",
                (int(candidate["id"]), attempt_no, outcome, status_code, error, attempted_at),
            )
            touched.add(int(candidate["id"]))
            imp.counts["webhook_delivery_attempts"]["created"] += 1
            return
        raise ValidationError(
            f"webhook attempt {attempt_no} for {subscription_name}/{event_type} "
            "has no delivery it can belong to; delivered deliveries "
            "are terminal history"
        )

    imp._each("webhook_delivery_attempts", rows, handle)
