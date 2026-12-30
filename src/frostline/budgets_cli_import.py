"""Budgets actuals CSV import: row reader and import leaf handler.

Split from :mod:`frostline.commands_budgets` (which owns the
remaining leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path
from typing import Any

from frostline import budgets
from frostline.budgets_common import MAX_IMPORT_ROWS
from frostline.command_scaffold import emit_result
from frostline.errors import ValidationError

# Plain ASCII integers only: int() alone would also accept unicode
# digits and underscore separators, which must not silently fold
# into a month or an amount.
_PLAIN_INT = re.compile(r"-?[0-9]+\Z")


def _read_import_rows(path: str) -> list[dict[str, Any]]:
    """Read the actuals CSV; amounts/months must be plain integers."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValidationError(f"cannot read import file {path}: {exc.strerror or exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValidationError(f"cannot read import file {path}: not valid UTF-8") from exc
    reader = csv.DictReader(text.splitlines())
    header = [(name or "").strip().lower() for name in reader.fieldnames or []]
    fields = set(header)
    required = {"centre", "category", "month", "amount_cents"}
    if not required <= fields or len(header) != len(fields):
        raise ValidationError(
            "import file needs a header row with centre,category,month,amount_cents"
        )
    rows: list[dict[str, Any]] = []
    for index, raw in enumerate(reader, start=2):
        if raw is None or not any(
            isinstance(value, str) and value.strip() for value in raw.values()
        ):
            continue
        if None in raw:
            raise ValidationError(f"import line {index}: more fields than the header row")
        if len(rows) >= MAX_IMPORT_ROWS:
            raise ValidationError(f"actual import is capped at {MAX_IMPORT_ROWS} rows")
        cleaned = {(key or "").strip().lower(): (value or "").strip() for key, value in raw.items()}
        if not _PLAIN_INT.match(cleaned["month"]) or not _PLAIN_INT.match(cleaned["amount_cents"]):
            raise ValidationError(
                f"import line {index}: month and amount_cents must be whole numbers"
            )
        try:
            month = int(cleaned["month"])
            amount = int(cleaned["amount_cents"])
        except ValueError as exc:  # absurdly long digit strings
            raise ValidationError(
                f"import line {index}: month and amount_cents must be whole numbers"
            ) from exc
        rows.append(
            {
                "centre": cleaned["centre"],
                "category": cleaned["category"],
                "month": month,
                "amount_cents": amount,
                "reference": cleaned.get("reference", ""),
                "note": cleaned.get("note", ""),
            }
        )
    return rows


def _import(args: argparse.Namespace) -> int:
    rows = _read_import_rows(args.path)
    return emit_result(
        args, budgets.import_actuals(args.conn, year=args.year, rows=rows, actor=args.actor)
    )
