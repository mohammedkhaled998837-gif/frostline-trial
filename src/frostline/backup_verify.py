"""Backup file verification: integrity, schema facts, checksums.

Split out of :mod:`frostline.backup` for size; creation, listing, and
restore all verify through these helpers so a backup is judged by the
same checks wherever it is touched.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from frostline import db as db_module

UTC = timezone.utc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def verify_database_file(path: str | Path) -> dict[str, Any]:
    """Integrity and schema facts about a database file, read-only."""
    target = Path(path).expanduser()
    result: dict[str, Any] = {
        "path": str(target),
        "exists": target.is_file(),
        "ok": False,
        "problems": [],
        "schema_version": None,
        "table_counts": {},
        "size_bytes": target.stat().st_size if target.is_file() else 0,
    }
    if not target.is_file():
        result["problems"] = [f"file not found: {target}"]
        return result
    uri = f"file:{quote(str(target.resolve()))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        result["problems"] = [f"cannot open database: {exc}"]
        return result
    try:
        conn.row_factory = sqlite3.Row
        problems = db_module.integrity_check(conn)
        result["problems"] = problems
        has_migrations = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()[0]
        if has_migrations:
            result["schema_version"] = db_module.schema_version(conn)
            result["table_counts"] = db_module.table_counts(conn)
        else:
            result["problems"] = [*problems, "no schema_migrations table; not a Frostline database"]
        result["ok"] = not result["problems"]
    except sqlite3.Error as exc:
        result["problems"] = [f"not a readable SQLite database: {exc}"]
    finally:
        conn.close()
    return result
