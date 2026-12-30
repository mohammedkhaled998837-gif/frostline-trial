"""Chain format and per-record verification, split from ``audit_export_verify``."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

from frostline.audit import entry_dict as _entry_dict

CHAIN_FORMAT = "frostline.audit_chain"
CHAIN_VERSION = 1
GENESIS_HASH = "0" * 64
_RECORD_FIELDS = ("id", "actor", "action", "entity", "entity_id", "detail", "created_at")
_MANIFEST_FIELDS = {"type", "version", "exported_at", "filters", "genesis"}
_FILTER_FIELDS = {"actor", "actor_prefix", "action_prefix", "entity", "entity_id", "since", "until"}
_TRAILER_FIELDS = {"type", "records", "total_matching", "truncated", "head_hash"}
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_SECRET_LOOKALIKE_RE = re.compile(r"\b(?:whsec|flp)_[A-Za-z0-9_-]{8,}")


def _scrub_value(value: Any) -> Any:
    """Credential lookalikes out of exported detail, at any depth."""
    if isinstance(value, str):
        return _SECRET_LOOKALIKE_RE.sub(
            lambda match: match.group(0).split("_", 1)[0] + "_***", value
        )
    if isinstance(value, dict):
        return {key: _scrub_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return value


def _scrub_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {**entry, "detail": _scrub_value(entry["detail"])}


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _record_hash(prev_hash: str, entry: dict[str, Any]) -> str:
    body = {field: entry[field] for field in _RECORD_FIELDS}
    return hashlib.sha256(prev_hash.encode("ascii") + b"\n" + _canonical(body)).hexdigest()


def _record_shape_problems(
    parsed: dict[str, Any], *, lineno: int, seq: int, prev_hash: str
) -> list[dict[str, Any]]:
    """Unauthenticated-shape problems: fields, seq, types, hashes."""
    problems: list[dict[str, Any]] = []
    expected_fields = {*_RECORD_FIELDS, "seq", "prev_hash", "hash"}
    if set(parsed) != expected_fields:
        # Anything outside the hashed field set is unauthenticated
        # text riding on a verified record; refuse the whole shape.
        problems.append(
            {"line": lineno, "problem": f"record fields are not exactly {sorted(expected_fields)}"}
        )
    seq_value = parsed.get("seq")
    if isinstance(seq_value, bool) or not isinstance(seq_value, int) or seq_value != seq:
        problems.append({"line": lineno, "problem": f"seq gap: expected {seq}, got {seq_value!r}"})
    problems.extend(
        {"line": lineno, "problem": f"record {field} is not text"}
        for field in ("actor", "action", "entity", "entity_id", "created_at")
        if field in parsed and not isinstance(parsed[field], str)
    )
    problems.extend(
        {"line": lineno, "problem": f"record {field} is not a hash"}
        for field in ("prev_hash", "hash")
        if not isinstance(parsed.get(field), str) or not _HASH_RE.match(str(parsed.get(field)))
    )
    if parsed.get("prev_hash") != prev_hash:
        problems.append({"line": lineno, "problem": "prev_hash does not match previous record"})
    return problems


def _check_record(
    parsed: dict[str, Any],
    *,
    lineno: int,
    seq: int,
    last_id: int,
    prev_hash: str,
    conn: sqlite3.Connection | None,
    problems: list[dict[str, Any]],
) -> tuple[int, str]:
    """Judge one record line; return the new ``(last_id, prev_hash)``."""
    problems.extend(_record_shape_problems(parsed, lineno=lineno, seq=seq, prev_hash=prev_hash))
    entry_id = parsed.get("id")
    if not isinstance(entry_id, int) or isinstance(entry_id, bool):
        problems.append({"line": lineno, "problem": "record id is not an integer"})
        return last_id, prev_hash
    if entry_id <= last_id:
        problems.append({"line": lineno, "problem": "record ids are not increasing"})
    missing = [field for field in _RECORD_FIELDS if field not in parsed]
    if missing:
        problems.append({"line": lineno, "problem": f"missing fields: {', '.join(missing)}"})
        return entry_id, str(parsed.get("hash", ""))
    if parsed.get("hash") != _record_hash(prev_hash, parsed):
        problems.append({"line": lineno, "problem": "hash mismatch: record was altered"})
    if conn is not None:
        row = conn.execute(
            "SELECT id, actor, action, entity, entity_id, detail, created_at "
            "FROM audit_log WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            problems.append({"line": lineno, "problem": "database_mismatch: row is gone"})
        elif _scrub_entry(_entry_dict(row)) != {field: parsed[field] for field in _RECORD_FIELDS}:
            problems.append({"line": lineno, "problem": "database_mismatch: row changed"})
    return entry_id, str(parsed.get("hash", ""))
