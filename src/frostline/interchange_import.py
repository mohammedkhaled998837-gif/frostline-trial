"""Snapshot import, all-or-nothing under a conflict policy; v1-44 still import.

The entity handler registry and the importer itself live in
:mod:`frostline.interchange_import_core` and are re-exported here;
this module validates the snapshot document and exposes the public
import entry points.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

from frostline import audit
from frostline import interchange_import_common as _common
from frostline.errors import ValidationError
from frostline.interchange_import_core import (
    _HANDLER_MODULES,
    _HANDLERS,
    _handler_for,
    _Importer,
)
from frostline.interchange_snapshot import (
    CONFLICT_POLICIES,
    ENTITY_TABLES,
    SNAPSHOT_ENTITIES,
    SNAPSHOT_FORMAT,
    SNAPSHOT_MIN_SCHEMA_VERSION,
    SNAPSHOT_SCHEMA_VERSION,
)
from frostline.validation import require_choice

__all__ = [
    "_HANDLERS",
    "_HANDLER_MODULES",
    "_Importer",
    "_handler_for",
    "import_snapshot",
    "import_snapshot_file",
]


def _validate_snapshot(snapshot: Any) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        raise ValidationError("snapshot must be a JSON object")
    snapshot = dict(snapshot)  # fill sections on a copy, not the caller's dict
    _common._judge_exported_at(snapshot)
    if snapshot.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError(
            f"snapshot format must be {SNAPSHOT_FORMAT!r}, got {snapshot.get('format')!r}"
        )
    version = snapshot.get("schema_version")
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or not SNAPSHOT_MIN_SCHEMA_VERSION <= version <= SNAPSHOT_SCHEMA_VERSION
    ):
        raise ValidationError(
            f"snapshot schema_version {version!r} is not supported "
            f"(reads versions {SNAPSHOT_MIN_SCHEMA_VERSION} to {SNAPSHOT_SCHEMA_VERSION})"
        )
    known = {"format", "schema_version", "exported_at", "counts", *SNAPSHOT_ENTITIES}
    unknown = sorted(str(key) for key in snapshot if key not in known)  # unknown sections refuse
    if unknown:
        raise ValidationError(f"snapshot carries unknown section(s): {', '.join(unknown)}")
    for entity in SNAPSHOT_ENTITIES:
        if entity in snapshot and not isinstance(snapshot[entity], list):
            raise ValidationError(f"snapshot {entity} must be a list")
        snapshot.setdefault(entity, [])
    counts = snapshot.get("counts")
    if counts is not None:
        if not isinstance(counts, dict):
            raise ValidationError("snapshot counts must be an object")
        for entity, declared in counts.items():
            if entity not in SNAPSHOT_ENTITIES:
                raise ValidationError(f"snapshot counts names unknown entity {entity!r}")
            if isinstance(declared, bool) or not isinstance(declared, int) or declared < 0:
                raise ValidationError(f"snapshot counts for {entity} must be a non-negative int")
            if declared != len(snapshot[entity]):
                raise ValidationError(
                    f"snapshot counts for {entity} declares {declared} row(s) but the "
                    f"snapshot carries {len(snapshot[entity])}; the file is corrupt or truncated"
                )
    return cast("dict[str, Any]", snapshot)


def _require_tables(conn: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    """Refuse rows the target database has no table for, clearly."""
    existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for entity in SNAPSHOT_ENTITIES:
        missing = [t for t in ENTITY_TABLES[entity] if t not in existing]
        if snapshot[entity] and missing:
            raise ValidationError(
                f"snapshot carries {entity} rows but no {missing[0]} table; upgrade Frostline"
            )
    if any(
        isinstance(row, dict) and str(row.get("site_code") or "").strip()
        for row in snapshot["chambers"]
    ) and not any(str(row[1]) == "site_id" for row in conn.execute("PRAGMA table_info(chambers)")):
        raise ValidationError("chambers assigned to sites but database predates multi-site")


def import_snapshot(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any],
    *,
    on_conflict: str = "skip",
    dry_run: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Import a snapshot dict: ``skip`` leaves, ``update`` overwrites, ``fail`` rejects."""
    if not isinstance(dry_run, bool):
        raise ValidationError(f"dry_run must be a boolean, got {dry_run!r}")
    _common._judge_actor(actor)
    policy = require_choice(on_conflict, CONFLICT_POLICIES, field="on_conflict")
    document = _validate_snapshot(snapshot)
    _require_tables(conn, document)
    importer = _Importer(conn, on_conflict=policy, actor=actor)
    conn.execute("SAVEPOINT frostline_snapshot_import")
    try:
        importer.run(document)
        applied = not dry_run and not importer.errors
        if applied:
            audit.record(
                conn,
                actor=actor,
                action="import.snapshot",
                entity="snapshot",
                detail={"on_conflict": policy, "counts": importer.counts},
            )
            conn.execute("RELEASE frostline_snapshot_import")
            if not conn.in_transaction:
                conn.commit()
        else:
            conn.execute("ROLLBACK TO frostline_snapshot_import")
            conn.execute("RELEASE frostline_snapshot_import")
    except BaseException:
        conn.execute("ROLLBACK TO frostline_snapshot_import")
        conn.execute("RELEASE frostline_snapshot_import")
        raise
    return {
        "on_conflict": policy,
        "dry_run": dry_run,
        "applied": applied,
        "counts": importer.counts,
        "errors": importer.errors,
    }


def import_snapshot_file(
    conn: sqlite3.Connection,
    path: str | Path,
    *,
    on_conflict: str = "skip",
    dry_run: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Import a snapshot JSON file; see :func:`import_snapshot`."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValidationError(f"snapshot file not found: {source}")
    document = _common._load_snapshot_file(source)
    summary = import_snapshot(conn, document, on_conflict=on_conflict, dry_run=dry_run, actor=actor)
    summary["path"] = str(source)
    return summary
