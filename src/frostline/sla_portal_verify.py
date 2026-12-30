"""Customer portal bundle CSV rendering and verification.

Split from :mod:`frostline.sla_portal` at the rendering/verify
seam; the names are re-exported there so callers keep one import
point.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from frostline.errors import ValidationError

Record = dict[str, Any]


def _safe_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection in exported text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _csv_text(columns: list[str], rows: list[Record]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_safe_cell(row.get(column, "")) for column in columns])
    return buffer.getvalue()


def verify_portal_bundle(directory: str | Path) -> Record:
    """Verify a portal bundle against its manifest checksums."""
    target = Path(directory).expanduser()
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        raise ValidationError(f"no manifest.json in portal directory {target}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read portal manifest {manifest_path}: {exc}") from exc
    problems: list[str] = []
    for entry in manifest.get("files", []):
        path = target / str(entry.get("name", ""))
        if not path.is_file():
            problems.append(f"missing file: {entry.get('name')}")
            continue
        payload = path.read_bytes()
        if len(payload) != entry.get("bytes"):
            problems.append(f"size mismatch: {entry.get('name')}")
        if hashlib.sha256(payload).hexdigest() != entry.get("sha256"):
            problems.append(f"checksum mismatch: {entry.get('name')}")
    return {
        "directory": str(target),
        "customer_code": manifest.get("customer_code", ""),
        "files_checked": len(manifest.get("files", [])),
        "ok": not problems,
        "problems": problems,
    }
