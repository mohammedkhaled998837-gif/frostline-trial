"""Feature-flag handlers for snapshot import (version 19).

Split from :mod:`frostline.interchange_import_operators` at the
domain seam so neither module crosses the size cap; the shared
row helpers live there. Flags and overrides reconcile normally
-- an override's site or customer must already exist -- and the
change history is an append-only ledger consumed one-for-one
identical, so recorded history can never be rewritten.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.flags import SUBJECT_TYPES
from frostline.interchange_import_common import (
    _flag,
    _int,
    _required_timestamp,
    _text,
)
from frostline.interchange_import_operators import (
    _flag_key,
    _flag_row,
    _free,
    _ledger,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_HISTORY_ACTIONS = ("created", "updated", "override_set", "override_removed")


def import_feature_flags(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        key = _flag_key(row, "key")
        created = _required_timestamp(row, "created_at")
        updated = _required_timestamp(row, "updated_at")
        if updated < created:
            raise ValidationError(f"feature flag {key} was updated before it was created")
        values = (
            key,
            optional_text(_text(row, "description"), field="description", max_length=500),
            _flag(row, "enabled", default=0),
            require_int_range(
                _int(row, "rollout_percent"), field="rollout_percent", minimum=0, maximum=100
            ),
            created,
            _free(row, "created_by", max_length=80),
            updated,
            _free(row, "updated_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT id FROM feature_flags WHERE key = ? COLLATE NOCASE", (key,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "feature_flags",
            key,
            existing,
            insert_sql=(
                "INSERT INTO feature_flags (key, description, enabled, "
                "rollout_percent, created_at, created_by, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE feature_flags SET key = ?, description = ?, "
                "enabled = ?, rollout_percent = ?, created_at = ?, "
                "created_by = ?, updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("feature_flags", rows, handle)


def import_feature_flag_overrides(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        key = _flag_key(row)
        flag = _flag_row(imp, key)
        subject_type = require_choice(
            _text(row, "subject_type"), SUBJECT_TYPES, field="subject_type"
        )
        raw_code = _text(row, "subject_code")
        subject_code = require_code(raw_code, field="subject_code")
        if raw_code != subject_code:
            raise ValidationError(f"subject_code {raw_code!r} is not canonical")
        subject_sql = (
            "SELECT id FROM sites WHERE code = ?"
            if subject_type == "site"
            else "SELECT id FROM customers WHERE code = ?"
        )
        found = imp.conn.execute(subject_sql, (subject_code,)).fetchone()
        if found is None:
            raise NotFoundError(subject_type, subject_code)
        created = _required_timestamp(row, "created_at")
        if created < str(flag["created_at"]):
            raise ValidationError(f"override on {key} predates the flag's creation")
        values = (
            subject_type,
            subject_code,
            _flag(row, "enabled", default=0),
            created,
            _free(row, "created_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT id FROM feature_flag_overrides WHERE flag_id = ? "
            "AND subject_type = ? AND subject_code = ?",
            (int(flag["id"]), subject_type, subject_code),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "feature_flag_overrides",
            f"{key}/{subject_type}/{subject_code}",
            existing,
            insert_sql=(
                "INSERT INTO feature_flag_overrides (flag_id, "
                "subject_type, subject_code, enabled, created_at, "
                "created_by) VALUES (?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(flag["id"]), *values),
            update_sql=(
                "UPDATE feature_flag_overrides SET enabled = ?, "
                "created_at = ?, created_by = ? WHERE id = ?"
            ),
            update_params=(values[2], values[3], values[4], existing),
        )

    imp._each("feature_flag_overrides", rows, handle)


def _check_updated_detail(detail: dict[str, Any], key: str) -> None:
    fields = {"description", "enabled", "rollout_percent"}
    if not detail or not set(detail) <= fields:
        raise ValidationError(f"history for {key} updated detail names {sorted(detail)}")
    for field, change in detail.items():
        if (
            not isinstance(change, dict)
            or set(change) != {"from", "to"}
            or change["from"] == change["to"]
        ):
            raise ValidationError(f"history for {key} updated detail is not a change")
        for value in change.values():
            if field == "enabled" and not isinstance(value, bool):
                raise ValidationError(f"history for {key} enabled detail is not a change")
            if field == "description" and not isinstance(value, str):
                raise ValidationError(f"history for {key} description detail is not a change")
            if field == "rollout_percent":
                require_int_range(value, field="rollout_percent", minimum=0, maximum=100)


def _history_detail(row: dict[str, Any], action: str, key: str) -> str:
    raw = _text(row, "detail", default="{}")
    try:
        detail = json.loads(raw)
    except json.JSONDecodeError:
        raise ValidationError(f"history for {key} carries detail that is not JSON") from None
    if not isinstance(detail, dict) or json.dumps(detail, sort_keys=True) != raw:
        raise ValidationError(f"history for {key} detail is not a canonical JSON object")
    expected = {
        "created": {"enabled", "rollout_percent"},
        "override_set": {"subject_type", "subject_code", "enabled"},
        "override_removed": {"subject_type", "subject_code"},
    }.get(action)
    if expected is not None and set(detail) != expected:
        raise ValidationError(f"history for {key} {action} detail names {sorted(detail)}")
    if action == "updated":
        _check_updated_detail(detail, key)
    if action in ("created", "override_set") and not isinstance(detail["enabled"], bool):
        raise ValidationError(f"history for {key} enabled detail is not true or false")
    if action == "created":
        require_int_range(
            detail["rollout_percent"], field="rollout_percent", minimum=0, maximum=100
        )
    if "subject_type" in detail:
        require_choice(detail["subject_type"], SUBJECT_TYPES, field="subject_type")
        require_code(detail["subject_code"], field="subject_code")
    return raw


def import_feature_flag_history(imp: _Importer, rows: list[Any]) -> None:
    existing_rows = [
        tuple(row)
        for row in imp.conn.execute(
            "SELECT f.key, h.action, h.detail, h.actor, h.created_at "
            "FROM feature_flag_history h "
            "JOIN feature_flags f ON f.id = h.flag_id"
        )
    ]

    def handle(row: dict[str, Any]) -> tuple[Any, ...]:
        key = _flag_key(row)
        flag = _flag_row(imp, key)
        action = require_choice(_text(row, "action"), _HISTORY_ACTIONS, field="action")
        detail = _history_detail(row, action, key)
        actor = _free(row, "actor", max_length=80)
        created = _required_timestamp(row, "created_at")
        if created < str(flag["created_at"]):
            raise ValidationError(f"history for {key} predates the flag's creation")
        values = (key, action, detail, actor, created)

        def insert() -> None:
            imp.conn.execute(
                "INSERT INTO feature_flag_history (flag_id, action, "
                "detail, actor, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(flag["id"]), action, detail, actor, created),
            )

        return values, f"{key}@{created}", insert

    _ledger(imp, "feature_flag_history", rows, existing_rows, handle)
