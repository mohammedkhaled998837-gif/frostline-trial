"""Budget actual posting: validation, insertion, and bulk import.

Split from ``budgets_actuals`` (single posting and listing);
``budgets_actuals`` re-exports these names so callers see one
module. This module imports nothing from ``budgets_actuals``, so
either module can be imported first.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline import db as db_module
from frostline.budgets_centres import active_centre_row
from frostline.budgets_common import (
    MAX_AMOUNT_CENTS,
    MAX_IMPORT_ROWS,
    Connection,
    Record,
    audit_budget,
    budget_row,
    clean_category,
    clean_month,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.errors import StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_code, require_int_range


def _posting_budget(conn: Connection, year: int) -> sqlite3.Row:
    budget = budget_row(conn, year)
    if budget["status"] == "draft":
        raise StateError(f"budget {budget['year']} is still a draft; approve it before posting")
    if budget["status"] == "locked":
        raise StateError(f"budget {budget['year']} is locked; the year is closed")
    return budget


def _clean_actual(
    *,
    category: str,
    month: int,
    amount_cents: int,
    reference: str,
    note: str,
) -> tuple[str, int, int, str, str]:
    amount = require_int_range(
        amount_cents, field="amount cents", minimum=-MAX_AMOUNT_CENTS, maximum=MAX_AMOUNT_CENTS
    )
    if amount == 0:
        raise ValidationError("amount cents must not be zero")
    return (
        clean_category(category),
        clean_month(month),
        amount,
        optional_text(reference, field="reference", max_length=120),
        optional_text(note, field="note"),
    )


def _insert_actual(
    conn: Connection,
    budget: sqlite3.Row,
    centre: sqlite3.Row,
    *,
    category: str,
    month: int,
    amount_cents: int,
    source: str,
    reference: str,
    note: str,
) -> int:
    cursor = conn.execute(
        "INSERT INTO budget_actuals (budget_id, cost_centre_id, category, month, "
        "amount_cents, source, reference, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(budget["id"]),
            int(centre["id"]),
            category,
            month,
            amount_cents,
            source,
            reference,
            note,
            now_ts(),
        ),
    )
    return int(cursor.lastrowid or 0)


def import_actuals(
    conn: Connection,
    *,
    year: int,
    rows: Sequence[Mapping[str, Any]],
    actor: str | None = None,
) -> Record:
    """Import actual rows atomically, skipping known references.

    Each row names ``cost_centre_code`` (or ``centre``), ``category``,
    ``month``, and ``amount_cents``, with optional ``reference`` and
    ``note``. Every row is validated before anything posts, so a bad
    file changes nothing. Rows whose reference already posted (in
    the database or earlier in the same file) are counted as
    duplicates and skipped, which makes re-imports safe.
    """
    require_budgets_schema(conn)
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
        raise ValidationError("actual rows must be a list of row mappings")
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValidationError(f"actual import is capped at {MAX_IMPORT_ROWS} rows")
    prepared: list[tuple[str, str, int, int, str, str]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise ValidationError(f"actual row {index} must be a mapping of fields")
        centre_code = row.get("cost_centre_code", row.get("centre", ""))
        reference = row.get("reference", "")
        note = row.get("note", "")
        try:
            normalized_centre = require_code(centre_code, field="cost centre code")
            clean = _clean_actual(
                category=row.get("category", ""),
                month=row.get("month", 0),
                amount_cents=row.get("amount_cents", 0),
                # Only an absent/None reference means "no reference";
                # a falsy hostile value must not silently drop the
                # dedupe key and let the row post twice.
                reference="" if reference is None else reference,
                note="" if note is None else note,
            )
        except ValidationError as exc:
            raise ValidationError(f"actual row {index}: {exc}") from exc
        prepared.append((normalized_centre, *clean))
    with db_module.transaction(conn):
        budget = _posting_budget(conn, year)
        centres: dict[str, sqlite3.Row] = {}
        for centre_code, *_rest in prepared:
            if centre_code not in centres:
                centres[centre_code] = active_centre_row(conn, centre_code)
        seen = {
            str(row["reference"])
            for row in conn.execute(
                "SELECT reference FROM budget_actuals WHERE budget_id = ? AND reference <> ''",
                (int(budget["id"]),),
            )
        }
        posted = 0
        skipped = 0
        posted_cents = 0
        for centre_code, category, month, amount, reference, note in prepared:
            if reference and reference in seen:
                skipped += 1
                continue
            _insert_actual(
                conn,
                budget,
                centres[centre_code],
                category=category,
                month=month,
                amount_cents=amount,
                source="import",
                reference=reference,
                note=note,
            )
            if reference:
                seen.add(reference)
            posted += 1
            posted_cents += amount
        audit_budget(
            conn,
            actor,
            "budget.actual.import",
            "budget",
            int(budget["year"]),
            {"posted": posted, "skipped_duplicates": skipped, "posted_cents": posted_cents},
        )
        return {
            "year": int(budget["year"]),
            "posted": posted,
            "skipped_duplicates": skipped,
            "posted_cents": posted_cents,
        }
