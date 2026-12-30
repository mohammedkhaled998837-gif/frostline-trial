"""Tamper-evident export of the audit trail as a hash-chained JSONL file.

``audit_query`` exports for reading; this module exports for proof.
Each exported record carries the SHA-256 of the previous record, so
editing, deleting, reordering, or truncating the file breaks the
chain at a named line. A manifest line opens the file and a trailer
line closes it with the record count and head hash, which makes a
missing tail detectable instead of silently shorter.

The chain proves the file was not changed after export. It cannot
prove the database itself was honest before export; ``verify``
against the live database additionally checks that every exported
record still matches the row it came from.

Detail payloads are decoded and secret-redacted exactly as in
``audit_query`` before hashing, so the chain covers what the file
actually shows and no secret leaves in the export.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from frostline.audit_export_summary import summary_by_action
from frostline.audit_query import (
    DEFAULT_EXPORT_LIMIT,
    MAX_EXPORT_ROWS,
    AuditFilterKwargs,
    AuditFilters,
    _entry_dict,
    _filter_clauses,
    require_export_target,
)
from frostline.db import transaction
from frostline.errors import ConflictError
from frostline.timeutil import format_ts, utcnow
from frostline.validation import capped_limit, where_clause

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = ["export_chain", "summary_by_action", "verify_chain"]


def _select(
    conn: sqlite3.Connection,
    *,
    limit: int,
    filters: AuditFilters,
) -> tuple[list[dict[str, Any]], int]:
    clauses, params = _filter_clauses(filters)
    where = where_clause(clauses)
    # Count and rows from one snapshot, so a concurrent writer
    # cannot make total_matching/truncated describe another export.
    with transaction(conn):
        total_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM audit_log {where}",  # noqa: S608
            params,
        ).fetchone()
        rows = conn.execute(
            f"SELECT id, actor, action, entity, entity_id, detail, created_at "  # noqa: S608
            f"FROM audit_log {where} ORDER BY id ASC LIMIT ?",
            [*params, limit],
        ).fetchall()
    return [_scrub_entry(_entry_dict(row)) for row in rows], int(total_row["n"])


def export_chain(
    conn: sqlite3.Connection,
    out_path: str | Path,
    *,
    overwrite: bool = False,
    limit: int = DEFAULT_EXPORT_LIMIT,
    **filter_kwargs: Unpack[AuditFilterKwargs],
) -> dict[str, Any]:
    """Export filtered entries oldest-first as a hash-chained JSONL file.

    Refuses symlinks, directories, and existing files without
    ``overwrite``, matching ``audit_query.export_audit``. The result
    names the head hash so an operator can record it elsewhere; a
    chain whose head is anchored outside the file also detects a
    wholesale rewrite.
    """
    limit = capped_limit(limit, maximum=MAX_EXPORT_ROWS)
    target = require_export_target(out_path, overwrite=overwrite)
    filters = AuditFilters(**filter_kwargs)
    entries, total = _select(conn, limit=limit, filters=filters)
    lines = [
        json.dumps(
            {
                "type": CHAIN_FORMAT,
                "version": CHAIN_VERSION,
                "exported_at": format_ts(utcnow()),
                "filters": filters.as_dict(),
                "genesis": GENESIS_HASH,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
    ]
    prev_hash = GENESIS_HASH
    for seq, entry in enumerate(entries, start=1):
        digest = _record_hash(prev_hash, entry)
        lines.append(
            json.dumps(
                {**entry, "seq": seq, "prev_hash": prev_hash, "hash": digest},
                sort_keys=True,
                ensure_ascii=False,
            )
        )
        prev_hash = digest
    lines.append(
        json.dumps(
            {
                "type": "trailer",
                "records": len(entries),
                "total_matching": total,
                "truncated": total > len(entries),
                "head_hash": prev_hash,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
    )
    try:
        if str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        # O_NOFOLLOW closes the check-then-write race: a symlink
        # swapped in after the checks above is refused by the
        # kernel instead of followed into somebody else's file.
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        flags |= os.O_TRUNC if overwrite else os.O_EXCL
        descriptor = os.open(target, flags, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(("\n".join(lines) + "\n").encode("utf-8"))
    except (OSError, UnicodeEncodeError) as exc:
        raise ConflictError(f"cannot write export to {target}: {exc}") from None
    return {
        "path": str(target),
        "format": "jsonl-chain",
        "records": len(entries),
        "total_matching": total,
        "truncated": total > len(entries),
        "head_hash": prev_hash,
    }


# Chain verification lives in ``audit_export_verify`` (split for
# size); re-exported here so callers see one audit export module.
from frostline.audit_export_verify import (  # noqa: E402
    _FILTER_FIELDS,  # noqa: F401
    _HASH_RE,  # noqa: F401
    _MANIFEST_FIELDS,  # noqa: F401
    _RECORD_FIELDS,  # noqa: F401
    _SECRET_LOOKALIKE_RE,  # noqa: F401
    _TRAILER_FIELDS,  # noqa: F401
    CHAIN_FORMAT,
    CHAIN_VERSION,
    GENESIS_HASH,
    _canonical,  # noqa: F401
    _check_record,  # noqa: F401
    _completeness_problems,  # noqa: F401
    _manifest_filters,  # noqa: F401
    _parse_line,  # noqa: F401
    _read_lines,  # noqa: F401
    _record_hash,
    _record_shape_problems,  # noqa: F401
    _scrub_entry,
    _scrub_value,  # noqa: F401
    _trailer_problems,  # noqa: F401
    verify_chain,
)
