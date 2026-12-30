"""Cleaning and presentation for monthly chamber energy budgets.

Stored rows are re-judged fail-closed here: a hand-restored row
that is not exactly what the service would have written is
incoherent, never presented leniently.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from frostline.energy import format_kwh
from frostline.errors import DatabaseError, ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.timeutil import normalize_ts
from frostline.validation import (
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
)

MAX_BUDGET_MILLI_KWH = 1_000_000_000_000
MAX_ALERT_PERCENT = 200
MAX_NOTE = 200
_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})")

__all__ = [
    "MAX_ALERT_PERCENT",
    "MAX_BUDGET_MILLI_KWH",
    "MAX_NOTE",
    "_clean_alert",
    "_clean_budget",
    "_clean_month",
    "_clean_note",
    "_present",
]


def _clean_month(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"period month must be YYYY-MM, got {value!r}")
    match = _MONTH.fullmatch(value.strip())
    if match is None:
        raise ValidationError(f"period month must be YYYY-MM, got {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if year < 1 or not 1 <= month <= 12:
        raise ValidationError(f"period month must be a real month, got {value!r}")
    return f"{year:04d}-{month:02d}"


def _clean_budget(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_BUDGET_MILLI_KWH:
        raise ValidationError(f"budget must be 1-{MAX_BUDGET_MILLI_KWH} milli-kWh, got {value!r}")
    return value


def _clean_alert(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_ALERT_PERCENT:
        raise ValidationError(f"alert percent must be 1-{MAX_ALERT_PERCENT}, got {value!r}")
    return value


def _clean_note(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"budget note must be text, got {value!r}")
    cleaned = optional_text(value, field="budget note", max_length=MAX_NOTE)
    refuse_hostile_text(cleaned, field="budget note", refuse_invisible=True)
    refuse_folding_lookalikes(cleaned, field="budget note")
    return cleaned


def _present(row: sqlite3.Row) -> dict[str, Any]:
    try:
        if type(row["enabled"]) is not int or row["enabled"] not in (0, 1):
            raise DatabaseError(
                f"chamber energy budget row {row['id']} is incoherent: "
                f"enabled {row['enabled']!r} is not 0 or 1"
            )
        checks = (
            ("chamber_code", require_code(row["chamber_code"], field="chamber code")),
            ("period_month", _clean_month(row["period_month"])),
            ("budget_milli_kwh", _clean_budget(row["budget_milli_kwh"])),
            ("alert_percent", _clean_alert(row["alert_percent"])),
            ("note", _clean_note(row["note"])),
        )
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise DatabaseError(
                    f"chamber energy budget row {row['id']} is incoherent: {field} is not canonical"
                )
        for field in ("created_by", "updated_by"):
            if not row[field] or clean_actor(row[field]) != row[field]:
                raise DatabaseError(
                    f"chamber energy budget row {row['id']} is incoherent: {field} is not canonical"
                )
        for field in ("created_at", "updated_at"):
            if (
                not isinstance(row[field], str)
                or normalize_ts(row[field], field=field) != row[field]
            ):
                raise DatabaseError(
                    f"chamber energy budget row {row['id']} is incoherent: {field} is not canonical"
                )
        if row["updated_at"] < row["created_at"]:
            raise DatabaseError(
                f"chamber energy budget row {row['id']} is incoherent: "
                "updated_at is before created_at"
            )
    except (ValidationError, OverflowError) as exc:
        raise DatabaseError(f"chamber energy budget row {row['id']} is incoherent: {exc}") from None
    fields = (
        "chamber_code",
        "period_month",
        "budget_milli_kwh",
        "alert_percent",
        "note",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
    )
    return {
        "id": int(row["id"]),
        **{field: row[field] for field in fields},
        "budget_kwh": format_kwh(int(row["budget_milli_kwh"])),
        "enabled": bool(row["enabled"]),
    }
