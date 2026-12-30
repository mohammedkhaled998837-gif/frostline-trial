"""Policy terms, ABC classification, and shared count-policy helpers.

Split from :mod:`frostline.count_policies` at the terms seam: the
status/class vocabularies, term bounds and validation, velocity
classification, and the trailing-window arithmetic live here as a
leaf module; ``count_policies`` re-exports them so it stays the
one import surface for the domain.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import require_int_range

POLICY_STATUSES = ("draft", "active", "retired")
SCHEDULE_STATUSES = ("scheduled", "task_created", "completed", "cancelled")
ABC_CLASSES = ("A", "B", "C")
MAX_WINDOW_DAYS = 3650
MAX_FREQUENCY_DAYS = 3650
MAX_VELOCITY_UNITS = 10**12
MAX_COUNT_MINUTES = 7 * 24 * 60
TERM_FIELDS = (
    "window_days",
    "a_min_velocity_units",
    "b_min_velocity_units",
    "a_frequency_days",
    "b_frequency_days",
    "c_frequency_days",
    "tolerance_bps",
    "count_minutes",
)


def _due_sort_key(item: dict[str, Any]) -> tuple[int, int, int, str]:
    """Worst-first order for due locations: never-counted, overdue, velocity."""
    return (
        0 if item["never_counted"] else 1,
        -(item["days_overdue"] or 0),
        -int(item["velocity_units"]),
        str(item["location_code"]),
    )


def _terms_values(terms: dict[str, int]) -> tuple[int, ...]:
    """Term values in column order for INSERT/UPDATE binding."""
    return tuple(terms[field] for field in TERM_FIELDS)


def _as_of(value: str | date | None, *, field: str = "as of") -> date:
    if value is None:
        return today_utc()
    if isinstance(value, datetime) or not isinstance(value, (str, date)):
        raise ValidationError(f"{field} must be a date like 2026-12-26, got {value!r}")
    if isinstance(value, date):
        return value
    return parse_date(value, field=field)


def _validate_terms(terms: dict[str, int]) -> None:
    if terms["a_min_velocity_units"] <= terms["b_min_velocity_units"]:
        raise ValidationError(
            "a_min_velocity_units must be greater than b_min_velocity_units, got "
            f"{terms['a_min_velocity_units']} and {terms['b_min_velocity_units']}"
        )
    if not (terms["a_frequency_days"] <= terms["b_frequency_days"] <= terms["c_frequency_days"]):
        raise ValidationError(
            "count frequencies must satisfy a <= b <= c days, got "
            f"{terms['a_frequency_days']}/{terms['b_frequency_days']}/"
            f"{terms['c_frequency_days']}"
        )


def _clean_terms(
    *,
    window_days: int,
    a_min_velocity_units: int,
    b_min_velocity_units: int,
    a_frequency_days: int,
    b_frequency_days: int,
    c_frequency_days: int,
    tolerance_bps: int,
    count_minutes: int,
) -> dict[str, int]:
    terms = {
        "window_days": require_int_range(
            window_days, field="window days", minimum=1, maximum=MAX_WINDOW_DAYS
        ),
        "a_min_velocity_units": require_int_range(
            a_min_velocity_units,
            field="a_min_velocity_units",
            minimum=1,
            maximum=MAX_VELOCITY_UNITS,
        ),
        "b_min_velocity_units": require_int_range(
            b_min_velocity_units,
            field="b_min_velocity_units",
            minimum=0,
            maximum=MAX_VELOCITY_UNITS,
        ),
        "a_frequency_days": require_int_range(
            a_frequency_days,
            field="a_frequency_days",
            minimum=1,
            maximum=MAX_FREQUENCY_DAYS,
        ),
        "b_frequency_days": require_int_range(
            b_frequency_days,
            field="b_frequency_days",
            minimum=1,
            maximum=MAX_FREQUENCY_DAYS,
        ),
        "c_frequency_days": require_int_range(
            c_frequency_days,
            field="c_frequency_days",
            minimum=1,
            maximum=MAX_FREQUENCY_DAYS,
        ),
        "tolerance_bps": require_int_range(
            tolerance_bps, field="tolerance_bps", minimum=0, maximum=10000
        ),
        "count_minutes": require_int_range(
            count_minutes, field="count_minutes", minimum=1, maximum=MAX_COUNT_MINUTES
        ),
    }
    _validate_terms(terms)
    return terms


def abc_class(policy: sqlite3.Row, velocity_units: int) -> str:
    """A at or above the A threshold, B at or above B, else C."""
    if velocity_units >= int(policy["a_min_velocity_units"]):
        return "A"
    if velocity_units >= int(policy["b_min_velocity_units"]):
        return "B"
    return "C"


def _window(policy: sqlite3.Row, as_of: date) -> tuple[str, str]:
    try:
        start = as_of - timedelta(days=int(policy["window_days"]) - 1)
    except OverflowError:
        start = date.min
    return format_date(start), format_date(as_of)
