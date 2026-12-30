"""API key and retention handlers for snapshot import (version 18).

API keys are bearer credentials, so a snapshot carries metadata
only: no hash is exported, a row that tries to smuggle a key
(``api_key`` / ``key`` / ``key_hash``, or a key lookalike in free
text) is refused, and a restored key is inserted with a
deterministic unusable hash marker. Its record, scopes, usage
evidence, and revoked state restore exactly, but the plaintext
will not verify; the operator reissues it and ``doctor`` warns
while an active key carries the marker. Updating an existing key
never touches a real stored hash, so reconciling against the
live database cannot kill a working credential, and a revoked
key is terminal identical-only history.

Retention policies are keyed by their allowlisted target and
reconcile normally. Sweeps are the append-only ledger, consumed
one-for-one identical like the portal access log, so identical
sweeps in one document stay two ledger rows and a recorded
sweep can never be rewritten. A sweep for the archive-only
``readings`` target is refused: sweeps never ledger it.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.api_keys import KEY_STATUSES, SCOPES
from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _opt_timestamp,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
)
from frostline.retention import MAX_BATCH_SIZE, MAX_BATCHES, MAX_RETAIN_DAYS, POLICY_STATUSES
from frostline.retention import TARGETS as RETENTION_TARGETS
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_int_range,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

# A restored key's hash: 64 characters to satisfy the column
# check, but carrying non-hex letters so it can never equal the
# SHA-256 hex digest verification computes, and derived from the
# key identity so re-imports converge on the same row. Doctor
# counts active keys still carrying this prefix.
RESTORED_KEY_HASH_PREFIX = "snapshot-restored-"
_PREFIX = re.compile(r"flk_[A-Za-z0-9_-]{8}")
_KEY_LOOKALIKE = re.compile(r"flk_[A-Za-z0-9_-]{8,}")
_KEY_FIELDS = (
    "name",
    "key_prefix",
    "scopes",
    "status",
    "expires_at",
    "last_used_at",
    "usage_count",
    "created_at",
    "created_by",
    "revoked_at",
    "revoked_by",
    "revoke_reason",
)
_SWEEP_FIELDS = (
    "target",
    "cutoff_at",
    "retain_days",
    "rows_deleted",
    "batches",
    "note",
    "swept_at",
    "swept_by",
)


def _restored_hash(name: str, key_prefix: str, created_at: str) -> str:
    identity = f"{name.lower()}|{key_prefix}|{created_at}".encode()
    digest = hashlib.sha256(identity).hexdigest()
    return RESTORED_KEY_HASH_PREFIX + digest[: 64 - len(RESTORED_KEY_HASH_PREFIX)]


def _clean_free_text(row: dict[str, Any], field: str, *, max_length: int) -> str:
    cleaned = optional_text(_text(row, field), field=field, max_length=max_length)
    if _KEY_LOOKALIKE.search(cleaned):
        raise ValidationError(
            f"{field} carries what looks like an api key; snapshots never carry credential material"
        )
    return cleaned


def _key(imp: _Importer, name: str) -> Any:
    return imp.conn.execute(
        "SELECT * FROM api_keys WHERE name = ? COLLATE NOCASE", (name,)
    ).fetchone()


def _check_key_story(values: tuple[Any, ...]) -> None:
    """Judge status, expiry, and usage stamps against each other."""
    name, status, expires_at, last_used_at = (
        str(values[0]),
        str(values[3]),
        str(values[4]),
        str(values[5]),
    )
    usage_count, created_at, revoked_at = int(values[6]), str(values[7]), str(values[9])
    revoked_by, revoke_reason = str(values[10]), str(values[11])
    label = f"api key {name}"
    if expires_at and expires_at <= created_at:
        raise ValidationError(
            f"{label} expires at {expires_at}, not after its creation "
            f"{created_at}; it would be born expired"
        )
    if bool(last_used_at) != (usage_count > 0):
        raise ValidationError(f"{label} usage evidence disagrees: count and last use")
    if last_used_at and last_used_at < created_at:
        raise ValidationError(f"{label} was used at {last_used_at} before its creation")
    if last_used_at and expires_at and last_used_at >= expires_at:
        raise ValidationError(f"{label} was used at {last_used_at}, at or after its expiry")
    if status == "revoked" and not revoked_at:
        raise ValidationError(f"{label} is revoked but has no revoked_at")
    if status == "active" and (revoked_at or revoked_by or revoke_reason):
        raise ValidationError(f"{label} is active but carries revocation stamps")
    if revoked_at and revoked_at < created_at:
        raise ValidationError(f"{label} was revoked at {revoked_at} before its creation")
    if last_used_at and revoked_at and last_used_at > revoked_at:
        raise ValidationError(f"{label} was used at {last_used_at}, after its revocation")


def _key_values(row: dict[str, Any]) -> tuple[Any, ...]:
    """Validate one api key row into column values."""
    for field in ("api_key", "key", "key_hash"):
        if field in row:
            raise ValidationError(
                f"api key rows must not carry {field}; snapshots "
                "restore key metadata only, never credential material"
            )
    raw_name = _text(row, "name")
    name = require_text(raw_name, field="name", max_length=80)
    if raw_name != name:
        raise ValidationError(f"api key name {raw_name!r} is not canonical")
    if _KEY_LOOKALIKE.search(name):
        raise ValidationError(
            "name carries what looks like an api key; snapshots never carry credential material"
        )
    key_prefix = _text(row, "key_prefix").strip()
    if _PREFIX.fullmatch(key_prefix) is None:
        raise ValidationError(
            f"key_prefix must be the identifying prefix like flk_AbCd1234, got {key_prefix!r}"
        )
    scopes_raw = _text(row, "scopes").strip()
    granted = {part.strip() for part in scopes_raw.split(",") if part.strip()}
    scopes = tuple(scope for scope in SCOPES if scope in granted)
    if not scopes or granted != set(scopes):
        raise ValidationError(
            f"scopes must be a comma-joined subset of {', '.join(SCOPES)}, got {scopes_raw!r}"
        )
    if ",".join(scopes) != scopes_raw:
        raise ValidationError(
            f"scopes must be in hierarchy order and deduplicated, got {scopes_raw!r}"
        )
    status = require_choice(_text(row, "status", default="active"), KEY_STATUSES, field="status")
    expires_at = _opt_timestamp(row, "expires_at")
    last_used_at = _opt_timestamp(row, "last_used_at")
    usage_count = require_non_negative_int(_int(row, "usage_count"), field="usage_count")
    created_at = _required_timestamp(row, "created_at")
    revoked_at = _opt_timestamp(row, "revoked_at")
    revoked_by = _clean_free_text(row, "revoked_by", max_length=80)
    revoke_reason = _clean_free_text(row, "revoke_reason", max_length=500)
    values = (
        name,
        key_prefix,
        ",".join(scopes),
        status,
        expires_at,
        last_used_at,
        usage_count,
        created_at,
        _clean_free_text(row, "created_by", max_length=80),
        revoked_at,
        revoked_by,
        revoke_reason,
    )
    _check_key_story(values)
    return values


def import_api_keys(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _key_values(row)
        name, key_prefix, created_at = str(values[0]), str(values[1]), str(values[7])
        label = f"api key {name}"
        existing_row = _key(imp, name)
        # The hash is written only on insert, as the unusable
        # restored marker; an update never touches a real stored
        # hash or prefix, so a live credential survives
        # reconciliation. A marker key re-derives its marker from
        # the incoming identity so re-imports converge.
        marker = _restored_hash(name, key_prefix, created_at)
        if existing_row is not None and not str(existing_row["key_hash"]).startswith(
            RESTORED_KEY_HASH_PREFIX
        ):
            update_prefix = str(existing_row["key_prefix"])
            update_hash = str(existing_row["key_hash"])
        else:
            update_prefix, update_hash = key_prefix, marker
        _terminal_field_upsert(
            imp,
            "api_keys",
            name,
            existing_row,
            (*_KEY_FIELDS[:2], "key_hash", *_KEY_FIELDS[2:]),
            (values[0], update_prefix, update_hash, *values[2:]),
            label=label,
            terminal_statuses=("revoked",),
            guard_fields=_KEY_FIELDS,
            guard_values=values,
            insert_values=(values[0], values[1], marker, *values[2:]),
        )

    imp._each("api_keys", rows, handle)


def import_retention_policies(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        target = require_choice(_text(row, "target"), RETENTION_TARGETS, field="target")
        retain_days = require_int_range(
            _int(row, "retain_days"), field="retain_days", minimum=1, maximum=MAX_RETAIN_DAYS
        )
        status = require_choice(
            _text(row, "status", default="active"), POLICY_STATUSES, field="status"
        )
        created_at = _required_timestamp(row, "created_at")
        updated_at = _required_timestamp(row, "updated_at")
        if updated_at < created_at:
            raise ValidationError(
                f"retention policy {target} was updated at {updated_at} "
                f"before it was created at {created_at}"
            )
        values = (
            target,
            retain_days,
            status,
            optional_text(_text(row, "note"), field="note", max_length=500),
            created_at,
            _clean_free_text(row, "created_by", max_length=80),
            updated_at,
            optional_text(_text(row, "updated_by"), field="updated_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT target FROM retention_policies WHERE target = ?", (target,)
        ).fetchone()
        imp.upsert(
            "retention_policies",
            target,
            1 if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO retention_policies (target, retain_days, "
                "status, note, created_at, created_by, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE retention_policies SET retain_days = ?, "
                "status = ?, note = ?, created_at = ?, "
                "created_by = ?, updated_at = ?, updated_by = ? "
                "WHERE target = ?"
            ),
            update_params=(*values[1:], target),
        )

    imp._each("retention_policies", rows, handle)


def import_retention_sweeps(imp: _Importer, rows: list[Any]) -> None:
    # Existing ledger rows are read once, before any insert, and
    # consumed one-for-one identical: identical sweeps are two
    # ledger rows, and rows this import inserts must not satisfy
    # later rows in the same document.
    existing: dict[tuple[Any, ...], int] = {}
    for sweep in imp.conn.execute(
        "SELECT target, cutoff_at, retain_days, rows_deleted, "
        "batches, note, swept_at, swept_by FROM retention_sweeps"
    ):
        key = tuple(sweep[field] for field in _SWEEP_FIELDS)
        existing[key] = existing.get(key, 0) + 1

    def handle(row: dict[str, Any]) -> None:
        target = require_choice(_text(row, "target"), RETENTION_TARGETS, field="target")
        label = f"retention sweep {target}"
        if target == "readings":
            raise ValidationError(f"{label} cannot be ledgered; readings are archive-counts only")
        policy = imp.conn.execute(
            "SELECT created_at FROM retention_policies WHERE target = ?", (target,)
        ).fetchone()
        if policy is None:
            raise NotFoundError("retention policy", target)
        retain_days = require_int_range(
            _int(row, "retain_days"), field="retain_days", minimum=1, maximum=MAX_RETAIN_DAYS
        )
        cutoff_at = _required_timestamp(row, "cutoff_at")
        swept_at = _required_timestamp(row, "swept_at")
        if format_ts(parse_ts(swept_at) - timedelta(days=retain_days)) != cutoff_at:
            raise ValidationError(
                f"{label} cutoff {cutoff_at} is not {retain_days} day(s) before {swept_at}"
            )
        if swept_at < str(policy["created_at"]):
            raise ValidationError(f"{label} swept at {swept_at}, before its policy existed")
        rows_deleted = require_non_negative_int(_int(row, "rows_deleted"), field="rows_deleted")
        batches = require_int_range(
            _int(row, "batches"), field="batches", minimum=0, maximum=MAX_BATCHES
        )
        if bool(rows_deleted) != bool(batches) or batches > rows_deleted:
            raise ValidationError(f"{label} deleted {rows_deleted} row(s) in {batches} batch(es)")
        if rows_deleted > batches * MAX_BATCH_SIZE:
            raise ValidationError(
                f"{label} deleted {rows_deleted} row(s) in {batches} "
                f"batch(es) of at most {MAX_BATCH_SIZE}"
            )
        values = (
            target,
            cutoff_at,
            retain_days,
            rows_deleted,
            batches,
            optional_text(_text(row, "note"), field="note", max_length=500),
            swept_at,
            optional_text(_text(row, "swept_by"), field="swept_by", max_length=80),
        )
        if existing.get(values, 0):
            existing[values] -= 1
            if imp.conflict("retention_sweeps", f"{target}@{swept_at}") == "update":
                imp.counts["retention_sweeps"]["updated"] += 1
            return
        imp.conn.execute(
            "INSERT INTO retention_sweeps (target, cutoff_at, "
            "retain_days, rows_deleted, batches, note, swept_at, "
            "swept_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        imp.counts["retention_sweeps"]["created"] += 1

    imp._each("retention_sweeps", rows, handle)
