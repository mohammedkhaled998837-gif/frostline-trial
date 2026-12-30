"""CSV import for master data, readings, and opening stock.

Export lives in ``transfer_export`` and is re-exported here so callers
have one transfer module to import; the per-entity row handlers live
in ``transfer_rows``. This module is the import engine: header
validation, savepoint discipline, and reporting. Import is
deliberately conservative:

- Headers are validated strictly. Unknown columns and missing
  required columns are rejected with the expected column list, because
  a silently ignored column in a stock file is a warehouse incident.
  ``created_at`` is the one tolerated extra, so an export of customers,
  products, or locations can be re-imported as-is.
- Every row error is reported with its CSV line number (the header is
  line 1). By default the import is all-or-nothing: one bad row rolls
  the whole file back. ``skip_errors=True`` applies the good rows and
  reports the bad ones. ``dry_run=True`` validates and counts without
  persisting anything.
- Customers, products, and locations upsert by their natural key, so
  re-importing a corrected file converges instead of duplicating.
- Readings import is evidence loading: a reading outside the
  chamber limits raises an excursion however late the logger file
  arrives, to be acknowledged and resolved with a note, and the
  compliance report lists it. Exact duplicate readings are skipped
  and raise nothing twice; a conflicting temperature at a known
  timestamp is refused.
- Stock import states what the file is: ``entry_kind="receiving"``
  for a delivery, which must carry its ``authorization_number`` (spent
  once; a duplicate authorization is refused, never re-imported), or
  ``entry_kind="opening"`` for opening balance, which writes an
  ``opening`` movement per row and is charged receiving fees only
  when ``charge_receiving`` is chosen. A named opening reference is
  spent once, like a receiving authorization: applying a second
  opening file under the same reference is refused by name, so
  re-running the opening file cannot double the stock; a different
  opening file carries its own reference, and an unnamed opening
  import (recorded as ``OPENING-STOCK``) may still add balance.
  Within one file, a lot at a location may appear only once: a
  repeated row (identical, or with
  a different quantity or expiry) is a per-row error, never silently
  merged, because a pasted-twice line would otherwise double the
  quantity. The same lot split across different locations is fine,
  and a later opening file may still add to the lot. A blank
  ``expiry_date`` cell is allowed (the lot is recorded undated),
  but the summary warns how many lots in the file have no expiry
  date, so a date left blank by accident is noticed on the check
  instead of landing silently.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path
from typing import Any

from frostline import audit
from frostline.errors import ConflictError, ValidationError
from frostline.import_text import (
    check_delimiter_match,
    check_no_double_encoded_text,
    check_no_replacement_characters,
    csv_delimiter,
    read_import_file,
)
from frostline.inventory_common import require_unused_authorization
from frostline.transfer_export import EXPORT_ENTITIES, export_csv, export_to_file
from frostline.validation import require_code

__all__ = [
    "EXPORT_ENTITIES",
    "IMPORT_ENTITIES",
    "export_csv",
    "export_to_file",
    "import_csv",
    "import_file",
]


def _stock_entry(
    conn: sqlite3.Connection,
    entity: str,
    *,
    entry_kind: str,
    authorization_number: str,
    charge_receiving: bool,
) -> tuple[str, str]:
    """Judge the stock-entry choice before any row is written.

    Returns the canonical ``(entry_kind, reference)``: the spent-once
    authorization number for a receiving, or the opening reference
    (``OPENING-STOCK`` unless the operator named one).
    """
    if entity != "stock":
        if entry_kind or authorization_number or charge_receiving:
            raise ValidationError(
                "entry_kind, authorization_number, and charge_receiving "
                "only apply to a stock import"
            )
        return "", ""
    kind = entry_kind.strip().lower()
    if kind not in ("receiving", "opening"):
        raise ValidationError(
            "entry_kind is required for a stock import: choose "
            "'receiving' for a delivery under an authorization number, "
            "or 'opening' for opening balance"
        )
    if kind == "receiving":
        if charge_receiving:
            raise ValidationError(
                "charge_receiving only applies to opening balance; "
                "receiving is already charged as receiving"
            )
        return kind, require_unused_authorization(conn, authorization_number)
    if not authorization_number.strip():
        return kind, "OPENING-STOCK"
    reference = require_code(authorization_number, field="authorization_number")
    already = conn.execute(
        "SELECT id FROM movements WHERE kind = 'opening' AND reference = ? LIMIT 1",
        (reference,),
    ).fetchone()
    if already is not None:
        raise ConflictError(
            f"opening balance reference {reference} was already applied; "
            "a duplicate opening import is refused so the stock is not "
            "counted twice. If this is a different opening file, give "
            "it its own reference"
        )
    return kind, reference


def import_csv(
    conn: sqlite3.Connection,
    entity: str,
    text: str,
    *,
    actor: str | None = None,
    dry_run: bool = False,
    skip_errors: bool = False,
    entry_kind: str = "",
    authorization_number: str = "",
    charge_receiving: bool = False,
) -> dict[str, Any]:
    """Import CSV text; see the module docstring for the guarantees."""
    key = entity.strip().lower()
    if key not in _IMPORT_COLUMNS:
        raise ValidationError(
            f"cannot import {entity!r}; choose one of: {', '.join(IMPORT_ENTITIES)}"
        )
    stock_kind, stock_reference = _stock_entry(
        conn,
        key,
        entry_kind=entry_kind,
        authorization_number=authorization_number,
        charge_receiving=charge_receiving,
    )
    check_delimiter_match(text)
    check_no_replacement_characters(text)
    check_no_double_encoded_text(text)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=csv_delimiter(text))
    try:
        header = _validate_header(key, reader.fieldnames)
    except csv.Error as exc:
        raise ValidationError(f"malformed {key} CSV: {exc}") from None
    summary: dict[str, Any] = {
        "entity": key,
        "dry_run": dry_run,
        "applied": False,
        "total_rows": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "errors": [],
    }
    if key == "stock":
        summary["entry_kind"] = stock_kind
        summary["authorization_number"] = stock_reference if stock_kind == "receiving" else ""
        summary["charge_receiving"] = charge_receiving
        summary["undated_lots"] = 0
        summary["warnings"] = []
    conn.execute("SAVEPOINT frostline_import")
    try:
        _run_rows(
            conn,
            key,
            reader,
            header,
            actor=actor,
            skip_errors=skip_errors,
            summary=summary,
            entry_kind=stock_kind,
            reference=stock_reference,
            charge_receiving=charge_receiving,
        )
        entered = summary["created"] + summary["updated"] + summary["skipped"]
        # A file where every row failed entered nothing; calling it
        # applied would tell the operator the warehouse changed.
        applied = not dry_run and entered > 0 and (skip_errors or not summary["errors"])
        if applied:
            audit.record(
                conn,
                actor=actor,
                action="import.csv",
                entity=key,
                detail={
                    "created": summary["created"],
                    "updated": summary["updated"],
                    "skipped": summary["skipped"],
                    "errors": len(summary["errors"]),
                    "entry_kind": stock_kind,
                    "reference": stock_reference,
                    "charge_receiving": charge_receiving,
                },
            )
            conn.execute("RELEASE frostline_import")
            if not conn.in_transaction:
                conn.commit()
            summary["applied"] = True
        else:
            conn.execute("ROLLBACK TO frostline_import")
            conn.execute("RELEASE frostline_import")
            if summary["errors"] and not skip_errors:
                summary["created"] = summary["updated"] = summary["skipped"] = 0
                # Nothing landed, so no lot landed undated either.
                if key == "stock":
                    summary["undated_lots"] = 0
        if key == "stock" and summary["undated_lots"]:
            summary["warnings"] = [
                f"{summary['undated_lots']} lot(s) without an expiry date "
                "in this file; they are recorded with no expiry date, so "
                "check each blank expiry_date cell was left blank on "
                "purpose and not by accident"
            ]
    except csv.Error as exc:
        # Oversized fields and NUL bytes surface here mid-iteration;
        # they are malformed input, not a crash.
        conn.execute("ROLLBACK TO frostline_import")
        conn.execute("RELEASE frostline_import")
        raise ValidationError(f"malformed {key} CSV: {exc}") from None
    except BaseException:
        conn.execute("ROLLBACK TO frostline_import")
        conn.execute("RELEASE frostline_import")
        raise
    return summary


def import_file(
    conn: sqlite3.Connection,
    entity: str,
    path: str | Path,
    *,
    actor: str | None = None,
    dry_run: bool = False,
    skip_errors: bool = False,
    entry_kind: str = "",
    authorization_number: str = "",
    charge_receiving: bool = False,
) -> dict[str, Any]:
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValidationError(f"import file not found: {source}")
    text = read_import_file(source)
    summary = import_csv(
        conn,
        entity,
        text,
        actor=actor,
        dry_run=dry_run,
        skip_errors=skip_errors,
        entry_kind=entry_kind,
        authorization_number=authorization_number,
        charge_receiving=charge_receiving,
    )
    summary["path"] = str(source)
    return summary


# The import columns, header validation, and row runner live in
# transfer_import_core (split for size); re-exported here so
# callers see one transfer module. import_csv above reads them
# back from this namespace at call time, so this import must stay.
from frostline.transfer_import_core import (  # noqa: E402
    _IMPORT_COLUMNS,
    IMPORT_ENTITIES,
    _run_rows,
    _validate_header,
)
