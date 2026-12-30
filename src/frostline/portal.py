"""Customer statement packs: the monthly document bundle.

A statement pack is everything a customer needs to reconcile one
period, in one directory they can be sent as-is: the statement
(opening balance, every entry, closing and net owed), the invoices
issued in the period with their lines, invoices still open at period
end, credit notes, payments, a storage summary (unit-days and
handling volumes, lot by lot), and the SLA summary. The JSON
document carries all of it; CSV extracts and the plain-text
statement sit beside it; ``manifest.json`` checksums every file.

The bundle is deterministic: nothing in any file carries a
generation timestamp or the pack number, so regenerating a pack
over unchanged data produces byte-identical files and the same
content hash. The registry (see :mod:`frostline.portal_schema`)
keys on customer + period + content hash, so a regeneration reuses
the existing pack number and only a pack whose contents actually
moved registers as a new one, leaving the older pack as history.

Money is exact integer cents throughout, inherited from the
statement, which is the single source for balances: the pack never
recomputes what :mod:`frostline.billing_extras_statements` already
closed. Open-invoice balances are as of period end (payments after
the period do not rewrite them), matching the statement.
"""

from __future__ import annotations

import json
from pathlib import Path

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, ValidationError
from frostline.portal_document import PACK_KIND, build_statement_pack, month_window
from frostline.portal_schema import require_portal_schema

__all__ = [
    "PACK_KIND",
    "build_statement_pack",
    "export_statement_pack",
    "get_statement_pack",
    "list_statement_packs",
    "month_window",
    "verify_statement_pack",
]


def export_statement_pack(
    conn: Connection,
    customer_code: str,
    out_dir: str | Path,
    *,
    period_start: str,
    period_end: str,
    overwrite: bool = False,
    actor: str | None = None,
) -> Record:
    """Write a statement pack directory and register it.

    Regenerating over unchanged data rewrites byte-identical files
    and reuses the registered pack number, including in place: a
    directory already holding this exact pack needs no overwrite
    flag. A directory holding anything else needs ``overwrite``.
    """
    require_portal_schema(conn)
    target = _require_pack_directory(out_dir)
    if not isinstance(overwrite, bool):
        raise ValidationError(f"overwrite must be true or false, got {overwrite!r}")
    document = build_statement_pack(
        conn, customer_code, period_start=period_start, period_end=period_end
    )
    files = _pack_files(document)
    manifest, manifest_files = _manifest_for(document, files)
    if target.is_symlink():
        raise ValidationError(f"portal pack directory {target} is a symlink; refusing")
    if target.exists() and not target.is_dir():
        raise ConflictError(f"portal pack path {target} exists and is not a directory")
    if target.is_dir() and any(target.iterdir()) and not overwrite:
        same_pack = False
        manifest_path = target / "manifest.json"
        if manifest_path.is_file() and not manifest_path.is_symlink():
            try:
                existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = {}
            same_pack = (
                existing.get("kind") == PACK_KIND
                and existing.get("customer_code") == manifest["customer_code"]
                and existing.get("period_start") == manifest["period_start"]
                and existing.get("period_end") == manifest["period_end"]
                and existing.get("content_sha256") == manifest["content_sha256"]
            )
        if not same_pack:
            raise ConflictError(
                f"portal pack directory {target} is not empty; pass overwrite to replace it"
            )
    target.mkdir(parents=True, exist_ok=True)
    for name in sorted(files):
        _write_member(target / name, files[name].encode("utf-8"))
    manifest_path = target / "manifest.json"
    _write_member(
        manifest_path,
        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    with db_module.transaction(conn):
        pack, regenerated = _register_pack(
            conn, document, manifest, directory=str(target), actor=actor
        )
        audit.record(
            conn,
            actor=actor,
            action="portal.pack_export",
            entity="customer",
            entity_id=str(document["customer"]["code"]),
            detail={
                "pack_number": pack["number"],
                "period_start": document["period_start"],
                "period_end": document["period_end"],
                "content_sha256": manifest["content_sha256"],
                "directory": str(target),
                "regenerated": regenerated,
            },
        )
    return {
        **pack,
        "directory": str(target),
        "regenerated": regenerated,
        "files": manifest_files,
    }


# Pack member rendering and the pack registry live in sibling
# modules; re-exported here so ``portal`` is the one import surface.
# Imported before ``portal_verify``, which reads ``PACK_FILES``,
# ``_content_hash``, ``Connection``, ``Record`` and ``_present_pack``
# back from this module.
from frostline.portal_pack_files import PACK_FILES as PACK_FILES  # noqa: E402, PLC0414
from frostline.portal_pack_files import _content_hash as _content_hash  # noqa: E402, PLC0414
from frostline.portal_pack_files import _manifest_for, _pack_files  # noqa: E402
from frostline.portal_registry import Connection as Connection  # noqa: E402, PLC0414
from frostline.portal_registry import Record as Record  # noqa: E402, PLC0414
from frostline.portal_registry import _next_number as _next_number  # noqa: E402, PLC0414
from frostline.portal_registry import _present_pack as _present_pack  # noqa: E402, PLC0414
from frostline.portal_registry import _register_pack as _register_pack  # noqa: E402, PLC0414
from frostline.portal_verify import (  # noqa: E402
    _require_pack_directory,
    _write_member,
    get_statement_pack,
    list_statement_packs,
    verify_statement_pack,
)
