"""Statement pack verification and registry listing.

Split from :mod:`frostline.portal` (which owns pack export) so each
module stays reviewable. Verification refuses a manifest that
strips, duplicates, or invents entries, so a pack cannot be made
to "verify" by emptying its own file list.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from frostline.catalog import require_customer
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.portal import PACK_FILES, Connection, Record, _content_hash, _present_pack
from frostline.portal_document import PACK_KIND
from frostline.portal_schema import require_portal_schema
from frostline.validation import require_pagination, require_text, where_clause


def _verify_entries(target: Path, entries: list[Any]) -> list[str]:
    """Checksum problems for each manifest file entry."""
    problems: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("manifest file entry is not an object")
            continue
        name = str(entry.get("name", ""))
        if not name or Path(name).name != name:
            problems.append(f"unsafe file name in manifest: {name!r}")
            continue
        path = target / name
        if path.is_symlink():
            problems.append(f"symlinked file: {name}")
            continue
        if not path.is_file():
            problems.append(f"missing file: {name}")
            continue
        payload = path.read_bytes()
        if len(payload) != entry.get("bytes"):
            problems.append(f"size mismatch: {name}")
        if hashlib.sha256(payload).hexdigest() != entry.get("sha256"):
            problems.append(f"checksum mismatch: {name}")
    return problems


def _manifest_set_problems(entries: list[Any]) -> list[str]:
    """The manifest must list exactly the pack member set, once each."""
    names = [str(entry.get("name", "")) for entry in entries if isinstance(entry, dict)]
    problems = [
        f"duplicate file entry in manifest: {name}"
        for name in sorted(set(names))
        if names.count(name) > 1
    ]
    problems.extend(
        f"manifest does not list pack file: {name}" for name in PACK_FILES if name not in names
    )
    problems.extend(
        f"unexpected file entry in manifest: {name}"
        for name in sorted(set(names) - set(PACK_FILES))
    )
    return problems


def _require_pack_directory(value: str | Path) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValidationError(f"portal pack directory must be a path, got {value!r}")
    return Path(value).expanduser()


def _write_member(path: Path, payload: bytes) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.exists() and not path.is_file():
        raise ConflictError(f"portal pack member {path} exists and is not a file")
    path.write_bytes(payload)


def verify_statement_pack(directory: str | Path) -> Record:
    """Verify a statement pack against its manifest checksums."""
    target = _require_pack_directory(directory)
    manifest_path = target / "manifest.json"
    if manifest_path.is_symlink():
        raise ValidationError(f"portal pack manifest {manifest_path} is a symlink; refusing")
    if not manifest_path.is_file():
        raise ValidationError(f"no manifest.json in portal pack directory {target}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read portal pack manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValidationError(f"portal pack manifest {manifest_path} is not a JSON object")
    problems: list[str] = []
    if manifest.get("kind") != PACK_KIND:
        problems.append(f"manifest kind is {manifest.get('kind')!r}, not {PACK_KIND!r}")
    entries = manifest.get("files", [])
    if not isinstance(entries, list):
        problems.append("manifest files is not a list")
        entries = []
    problems.extend(_manifest_set_problems(entries))
    problems.extend(_verify_entries(target, entries))
    if all(isinstance(entry, dict) for entry in entries) and entries:
        try:
            recomputed = _content_hash(entries)
        except (KeyError, TypeError):
            recomputed = ""
        if recomputed != manifest.get("content_sha256"):
            problems.append("content hash mismatch: manifest does not match its file list")
    return {
        "directory": str(target),
        "customer_code": manifest.get("customer_code", ""),
        "period_start": manifest.get("period_start", ""),
        "period_end": manifest.get("period_end", ""),
        "content_sha256": manifest.get("content_sha256", ""),
        "files_checked": len(entries),
        "ok": not problems,
        "problems": problems,
    }


def list_statement_packs(
    conn: Connection,
    *,
    customer_code: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[Record]:
    """Registered packs, newest period first, optionally per customer."""
    require_portal_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if customer_code is not None:
        customer = require_customer(conn, customer_code)
        clauses.append("customer_id = ?")
        params.append(int(customer["id"]))
    where = where_clause(clauses)
    rows = conn.execute(
        f"SELECT * FROM portal_packs {where} "  # noqa: S608
        "ORDER BY period_end DESC, id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    return [_present_pack(conn, row) for row in rows]


def get_statement_pack(conn: Connection, number: str) -> Record:
    """One registered pack by number, or a typed not-found."""
    require_portal_schema(conn)
    normalized = require_text(number, field="pack number", max_length=40).strip().upper()
    row = conn.execute("SELECT * FROM portal_packs WHERE number = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("statement pack", normalized)
    return _present_pack(conn, row)
