"""Verification of hash-chained audit exports, split from ``audit_export``."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from frostline.audit_chain_io import parse_chain_line, read_chain_lines
from frostline.audit_query import AuditFilters, _filter_clauses
from frostline.errors import ValidationError
from frostline.validation import where_clause

__all__ = [
    "CHAIN_FORMAT",
    "CHAIN_VERSION",
    "GENESIS_HASH",
    "_FILTER_FIELDS",
    "_HASH_RE",
    "_MANIFEST_FIELDS",
    "_RECORD_FIELDS",
    "_SECRET_LOOKALIKE_RE",
    "_TRAILER_FIELDS",
    "_canonical",
    "_check_record",
    "_record_hash",
    "_record_shape_problems",
    "_scrub_entry",
    "_scrub_value",
    "verify_chain",
]

_read_lines = read_chain_lines
_parse_line = parse_chain_line


def _manifest_filters(
    manifest: dict[str, Any] | None, problems: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Judge the manifest strictly; return its filters when usable."""
    if manifest is None:
        return None
    filters = manifest.get("filters")
    valid = (
        set(manifest) == _MANIFEST_FIELDS
        and manifest.get("type") == CHAIN_FORMAT
        and manifest.get("version") == CHAIN_VERSION
        and not isinstance(manifest.get("version"), bool)
        and isinstance(manifest.get("exported_at"), str)
        and manifest.get("genesis") == GENESIS_HASH
        and isinstance(filters, dict)
        and set(filters) == _FILTER_FIELDS
        and all(
            value is None
            or isinstance(value, str)
            or (key == "entity_id" and isinstance(value, int))
            for key, value in filters.items()
        )
    )
    if not valid:
        problems.append(
            {"line": 1, "problem": "missing or unsupported chain manifest (genesis/filters)"}
        )
        return None
    return filters


def _trailer_problems(
    trailer: dict[str, Any] | None, *, records: int, prev_hash: str, lineno: int
) -> list[dict[str, Any]]:
    if trailer is None:
        return [{"line": lineno, "problem": "missing trailer: file may be truncated"}]
    problems: list[dict[str, Any]] = []
    total = trailer.get("total_matching")
    valid = (
        set(trailer) == _TRAILER_FIELDS
        and isinstance(trailer.get("records"), int)
        and not isinstance(trailer.get("records"), bool)
        and isinstance(total, int)
        and not isinstance(total, bool)
        and isinstance(trailer.get("truncated"), bool)
        and isinstance(trailer.get("head_hash"), str)
        and bool(_HASH_RE.match(str(trailer.get("head_hash"))))
        and total >= records
        and trailer.get("truncated") == (total > records)
    )
    if not valid:
        problems.append({"line": lineno, "problem": "trailer is inconsistent"})
    if trailer.get("records") != records:
        problems.append(
            {
                "line": lineno,
                "problem": f"trailer records {trailer.get('records')!r} != {records} present",
            }
        )
    if trailer.get("head_hash") != prev_hash:
        problems.append({"line": lineno, "problem": "trailer head_hash mismatch"})
    return problems


def _completeness_problems(
    conn: sqlite3.Connection,
    filters: dict[str, Any],
    *,
    records: int,
    exported_ids: list[int],
    lineno: int,
) -> list[dict[str, Any]]:
    """Exported ids must be the first matching rows under the filters."""
    try:
        clauses, params = _filter_clauses(AuditFilters(**filters))
    except ValidationError:
        return [{"line": 1, "problem": "manifest filters are not usable"}]
    expected_ids = [
        int(row["id"])
        for row in conn.execute(
            f"SELECT id FROM audit_log {where_clause(clauses)} "  # noqa: S608
            "ORDER BY id ASC LIMIT ?",
            [*params, records],
        )
    ]
    if expected_ids == exported_ids:
        return []
    return [
        {
            "line": lineno,
            "problem": "database_mismatch: exported ids are not the first matching audit rows",
        }
    ]


def verify_chain(
    path: str | Path,
    conn: sqlite3.Connection | None = None,
    *,
    expected_head_hash: str | None = None,
) -> dict[str, Any]:
    """Verify a hash-chained export, optionally against the live database.

    Every problem is reported with its line number; verification
    never raises for a tampered file, it returns ``ok: False``.
    With ``conn`` each record is also compared to the current
    ``audit_log`` row, so post-export edits to the database surface
    as ``database_mismatch`` problems, and the exported ids must be
    exactly the first matching rows under the manifest filters, so
    a record deleted from the file (hashes recomputed) is caught.
    ``expected_head_hash`` is the externally anchored head from
    export time; it is what catches truncation with a repaired
    trailer, which no unkeyed chain can catch on its own.
    """
    if expected_head_hash is not None and (
        not isinstance(expected_head_hash, str) or not _HASH_RE.match(expected_head_hash)
    ):
        raise ValidationError("expected_head_hash must be a 64-digit hex hash")
    lines = _read_lines(path)
    problems: list[dict[str, Any]] = []
    if not lines:
        return {"ok": False, "records": 0, "problems": [{"line": 0, "problem": "empty file"}]}
    manifest = _parse_line(lines[0], 1, problems)
    filters = _manifest_filters(manifest, problems)
    prev_hash = GENESIS_HASH
    records = 0
    exported_ids: list[int] = []
    last_id = 0
    trailer: dict[str, Any] | None = None
    for index, raw in enumerate(lines[1:], start=2):
        parsed = _parse_line(raw, index, problems)
        if parsed is None:
            continue
        if parsed.get("type") == "trailer":
            trailer = parsed
            if index != len(lines):
                problems.append({"line": index, "problem": "trailer is not the last line"})
            continue
        if trailer is not None:
            problems.append({"line": index, "problem": "record after trailer"})
            continue
        records += 1
        if isinstance(parsed.get("id"), int) and not isinstance(parsed.get("id"), bool):
            exported_ids.append(int(parsed["id"]))
        last_id, prev_hash = _check_record(
            parsed,
            lineno=index,
            seq=records,
            last_id=last_id,
            prev_hash=prev_hash,
            conn=conn,
            problems=problems,
        )
    problems.extend(
        _trailer_problems(trailer, records=records, prev_hash=prev_hash, lineno=len(lines))
    )
    if expected_head_hash is not None and prev_hash != expected_head_hash:
        problems.append(
            {"line": len(lines), "problem": "head_hash does not match the expected anchor"}
        )
    if conn is not None and filters is not None and records:
        problems.extend(
            _completeness_problems(
                conn,
                filters,
                records=records,
                exported_ids=exported_ids,
                lineno=len(lines),
            )
        )
    return {
        "ok": not problems,
        "records": records,
        "head_hash": prev_hash,
        "problems": problems,
    }


# Chain format and per-record checks live in ``audit_export_records``
# (split for size); re-exported here so callers see one module.
from frostline.audit_export_records import (  # noqa: E402
    _FILTER_FIELDS,
    _HASH_RE,
    _MANIFEST_FIELDS,
    _RECORD_FIELDS,
    _SECRET_LOOKALIKE_RE,
    _TRAILER_FIELDS,
    CHAIN_FORMAT,
    CHAIN_VERSION,
    GENESIS_HASH,
    _canonical,
    _check_record,
    _record_hash,
    _record_shape_problems,
    _scrub_entry,
    _scrub_value,
)
