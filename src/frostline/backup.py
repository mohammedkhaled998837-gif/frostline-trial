"""Verified backups, guarded restore, and the ``doctor`` health check.

A backup is only worth having if it is known-good, so creation uses
SQLite's online backup API (safe while the warehouse is running),
then verifies the copy's integrity and records a JSON manifest beside
it with the schema version, per-table row counts, and a SHA-256 of
the file. Restore re-verifies before touching anything, refuses
schema downgrades, and keeps a timestamped safety copy of whatever it
replaces.

The ``doctor`` health check lives in :mod:`frostline.backup_doctor`
and is re-exported here so callers keep one entry point.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.backup_doctor import doctor, parse_moment
from frostline.errors import DatabaseError, ValidationError
from frostline.timeutil import format_ts, now_ts, utcnow

UTC = timezone.utc

__all__ = [
    "create_backup",
    "doctor",
    "list_backups",
    "parse_moment",
    "restore_backup",
    "verify_database_file",
]

_LABEL_RE = re.compile(r"[^A-Za-z0-9._-]+")

_audit = audit.entity_recorder("database", "backup")


def create_backup(
    conn: sqlite3.Connection,
    *,
    directory: str | Path,
    actor: str | None = None,
    label: str = "",
    write_manifest: bool = True,
) -> dict[str, Any]:
    """Copy the live database into ``directory`` and verify the copy."""
    folder = Path(directory).expanduser()
    if folder.exists() and not folder.is_dir():
        raise ValidationError(f"backup directory is not a directory: {folder}")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DatabaseError(f"cannot create backup directory {folder}: {exc}") from None
    clean_label = _LABEL_RE.sub("-", label.strip()).strip("-.")
    stem = f"frostline-{_stamp(utcnow())}" + (f"-{clean_label}" if clean_label else "")
    target = folder / f"{stem}.db"
    counter = 2
    while target.exists():
        target = folder / f"{stem}-{counter}.db"
        counter += 1

    destination = sqlite3.connect(str(target))
    try:
        conn.backup(destination)
    finally:
        destination.close()

    verification = verify_database_file(target)
    if not verification["ok"]:
        target.unlink(missing_ok=True)
        raise DatabaseError(
            f"backup verification failed and the copy was removed: "
            f"{'; '.join(verification['problems'])}"
        )
    manifest: dict[str, Any] = {
        "path": str(target),
        "filename": target.name,
        "created_at": now_ts(),
        "schema_version": verification["schema_version"],
        "table_counts": verification["table_counts"],
        "size_bytes": target.stat().st_size,
        "sha256": _sha256(target),
        "label": clean_label,
    }
    if write_manifest:
        sidecar = target.with_suffix(".json")
        sidecar.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        manifest["manifest_path"] = str(sidecar)
    with conn:
        _audit(conn, actor, "create", "", {"path": str(target), "sha256": manifest["sha256"]})
    return manifest


def list_backups(directory: str | Path) -> list[dict[str, Any]]:
    """Backups in a directory, newest first; missing directory is empty."""
    folder = Path(directory).expanduser()
    if not folder.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True):
        entry: dict[str, Any] = {
            "path": str(path),
            "filename": path.name,
            "size_bytes": path.stat().st_size,
            "modified_at": format_ts(datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)),
            "schema_version": None,
            "sha256": "",
            "label": "",
            "manifest_ok": False,
        }
        sidecar = path.with_suffix(".json")
        if sidecar.is_file():
            try:
                manifest = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = None
            if isinstance(manifest, dict):
                entry["schema_version"] = manifest.get("schema_version")
                entry["sha256"] = str(manifest.get("sha256", ""))
                entry["label"] = str(manifest.get("label", ""))
                entry["manifest_ok"] = bool(entry["sha256"]) and (_sha256(path) == entry["sha256"])
        entries.append(entry)
    return entries


def restore_backup(
    source: str | Path,
    target: str | Path,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Replace ``target`` with a verified backup, keeping a safety copy.

    Refuses when the backup is corrupt, when it comes from a newer
    Frostline than this one, or when the target database has a newer
    schema than the backup (restoring would silently downgrade it).
    The caller must not hold the target open.
    """
    source_path = Path(source).expanduser()
    target_path = Path(target).expanduser()
    if target_path.is_dir():
        raise ValidationError(f"restore target is a directory: {target_path}")
    if target_path.exists() and source_path.resolve() == target_path.resolve():
        raise ValidationError("backup source and restore target are the same file")
    verification = verify_database_file(source_path)
    if not verification["ok"]:
        raise DatabaseError(
            f"refusing to restore unverified backup {source_path}: "
            f"{'; '.join(verification['problems'])}"
        )
    source_version = int(verification["schema_version"] or 0)
    if source_version > db_module.SCHEMA_VERSION:
        raise DatabaseError(
            f"backup schema version {source_version} is newer than this Frostline "
            f"supports ({db_module.SCHEMA_VERSION}); upgrade before restoring"
        )

    safety_copy = ""
    if target_path.is_file():
        existing = verify_database_file(target_path)
        existing_version = existing["schema_version"]
        if isinstance(existing_version, int) and existing_version > source_version:
            raise DatabaseError(
                f"target database schema version {existing_version} is newer than the "
                f"backup's {source_version}; refusing to downgrade it"
            )
        safety = target_path.with_name(f"{target_path.name}.pre-restore-{_stamp(utcnow())}.bak")
        counter = 2
        while safety.exists():
            safety = target_path.with_name(
                f"{target_path.name}.pre-restore-{_stamp(utcnow())}-{counter}.bak"
            )
            counter += 1
        shutil.copy2(target_path, safety)
        safety_copy = str(safety)

    if str(target_path.parent) not in ("", "."):
        target_path.parent.mkdir(parents=True, exist_ok=True)
    staging = target_path.with_name(f"{target_path.name}.restore-tmp")
    shutil.copy2(source_path, staging)
    staging.replace(target_path)
    for suffix in ("-wal", "-shm"):
        Path(f"{target_path}{suffix}").unlink(missing_ok=True)

    conn = db_module.connect(target_path)
    try:
        restored_version = db_module.schema_version(conn)
        with conn:
            _audit(
                conn,
                actor,
                "restore",
                "",
                {"source": str(source_path), "safety_copy": safety_copy},
            )
    finally:
        conn.close()
    return {
        "source": str(source_path),
        "target": str(target_path),
        "safety_copy": safety_copy,
        "schema_version_before": source_version,
        "schema_version_after": restored_version,
        "table_counts": verification["table_counts"],
        "restored_at": now_ts(),
    }


# Verification helpers live in ``backup_verify`` (split for size);
# re-exported here so callers keep one backup module.
from frostline.backup_verify import (  # noqa: E402
    _sha256,
    _stamp,
    verify_database_file,
)
