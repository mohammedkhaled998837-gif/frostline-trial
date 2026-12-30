"""Read-only inspection of the append-only audit trail.

``audit`` writes; this module answers questions about what was
written: filtered queries, exports for auditors, activity summaries,
retention reporting, and integrity checks. Nothing here updates or
deletes a row, and retention is reported, never enforced. Detail
payloads are decoded from JSON and secret-looking keys redacted with
the logging layer's rules before anything leaves the building.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Re-exported for the export modules, which present rows via here.
from frostline.audit import entry_dict as _entry_dict
from frostline.audit_reports import integrity_check, retention_report
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.timeutil import format_ts, utcnow
from frostline.transfer_export import _safe_cell
from frostline.validation import capped_limit, require_int_range, require_positive_int

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = [
    "EXPORT_COLUMNS",
    "EXPORT_FORMATS",
    "AuditFilterKwargs",
    "AuditFilters",
    "_entry_dict",
    "_filter_clauses",
    "_grouped_counts",
    "export_audit",
    "get_entry",
    "integrity_check",
    "query_audit",
    "retention_report",
    "summary",
]

DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
DEFAULT_EXPORT_LIMIT = 10000
MAX_EXPORT_ROWS = 100000
EXPORT_FORMATS = ("csv", "json")
EXPORT_COLUMNS = ("id", "actor", "action", "entity", "entity_id", "detail", "created_at")


def _audit_safe_cell(value: object) -> object:
    """Formula-injection guard that also sees through leading blanks.

    Spreadsheet imports trim leading spaces before deciding a cell is
    a formula, so ``" =2+2"`` is as live as ``"=2+2"``; the shared
    ``_safe_cell`` only checks the first character.
    """
    if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in (
        "=",
        "+",
        "-",
        "@",
        "|",
        "%",
    ):
        return "'" + value
    return _safe_cell(value)


def require_export_target(out_path: str | Path, *, overwrite: bool) -> Path:
    """The export path, refusing links, directories, and clobbering."""
    target = Path(out_path).expanduser()
    if target.is_symlink():
        # Writing through a planted link would overwrite whatever it
        # points at, overwrite flag or not.
        raise ConflictError(f"export target is a symlink: {target}")
    if target.is_dir():
        raise ConflictError(f"export target is a directory: {target}")
    if target.exists() and not overwrite:
        raise ConflictError(
            f"export target already exists: {target} (pass overwrite to replace it)"
        )
    return target


def query_audit(
    conn: sqlite3.Connection,
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    newest_first: bool = True,
    **filter_kwargs: Unpack[AuditFilterKwargs],
) -> dict[str, Any]:
    """Filtered audit entries, ordered by id (insertion order).

    ``total_matching`` counts every match so paging callers know how
    much is left; id order keeps same-second entries stable.
    """
    limit = capped_limit(limit, maximum=MAX_LIMIT)
    offset = require_int_range(offset, field="offset", minimum=0, maximum=MAX_EXPORT_ROWS)
    where, params, total = _where_and_total(conn, AuditFilters(**filter_kwargs))
    direction = "DESC" if newest_first else "ASC"
    rows = conn.execute(
        f"SELECT id, actor, action, entity, entity_id, detail, created_at "  # noqa: S608
        f"FROM audit_log {where} ORDER BY id {direction} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return {
        "entries": [_entry_dict(row) for row in rows],
        "returned": len(rows),
        "total_matching": total,
        "limit": limit,
        "offset": offset,
        "order": "newest_first" if newest_first else "oldest_first",
    }


def get_entry(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any]:
    """One audit entry by id, detail decoded and secrets redacted."""
    entry_id = require_positive_int(entry_id, field="entry_id")
    row = conn.execute(
        "SELECT id, actor, action, entity, entity_id, detail, created_at "
        "FROM audit_log WHERE id = ?",
        (entry_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("audit entry", entry_id)
    return _entry_dict(row)


def export_audit(
    conn: sqlite3.Connection,
    out_path: str | Path,
    *,
    export_format: str = "csv",
    overwrite: bool = False,
    limit: int = DEFAULT_EXPORT_LIMIT,
    **filter_kwargs: Unpack[AuditFilterKwargs],
) -> dict[str, Any]:
    """Export filtered entries to a CSV or JSON file, oldest first.

    CSV cells are formula-injection safe and details redacted in both
    formats. An existing file is refused unless ``overwrite`` is set;
    ``truncated`` reports whether ``limit`` cut the result short.
    """
    fmt = export_format.strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise ValidationError(
            f"export_format must be one of: {', '.join(EXPORT_FORMATS)}; got {export_format!r}"
        )
    limit = capped_limit(limit, maximum=MAX_EXPORT_ROWS)
    target = require_export_target(out_path, overwrite=overwrite)
    where, params, total = _where_and_total(conn, AuditFilters(**filter_kwargs))
    rows = conn.execute(
        f"SELECT id, actor, action, entity, entity_id, detail, created_at "  # noqa: S608
        f"FROM audit_log {where} ORDER BY id ASC LIMIT ?",
        [*params, limit],
    ).fetchall()
    entries = [_entry_dict(row) for row in rows]
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(EXPORT_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for entry in entries:
            flat = dict(entry)
            if not isinstance(flat["detail"], str):
                flat["detail"] = json.dumps(flat["detail"], sort_keys=True)
            writer.writerow({column: _audit_safe_cell(flat[column]) for column in EXPORT_COLUMNS})
        text = buffer.getvalue()
    else:
        text = (
            json.dumps(
                {
                    "exported_at": format_ts(utcnow()),
                    "rows": len(entries),
                    "total_matching": total,
                    "entries": entries,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
    try:
        if str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    except OSError as exc:
        raise ConflictError(f"cannot write export to {target}: {exc}") from None
    return {
        "path": str(target),
        "format": fmt,
        "rows": len(entries),
        "total_matching": total,
        "truncated": total > len(entries),
    }


# Activity summary lives in ``audit_activity_summary`` (split for
# size); re-exported here so callers see one audit query module.
from frostline.audit_activity_summary import summary  # noqa: E402

# Filter construction lives in ``audit_filters`` (split for size);
# re-exported here so callers see one audit query module.
from frostline.audit_filters import (  # noqa: E402,F401
    AuditFilterKwargs,
    AuditFilters,
    _filter_clauses,
    _grouped_counts,
    _prefix_clause,
    _where_and_total,
    _window_clauses,
)
