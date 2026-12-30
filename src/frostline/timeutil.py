"""Time handling: everything is stored in UTC, shown in UTC.

Cold-chain records are evidence. A temperature excursion log that mixes
local times across a daylight-saving change is worse than useless, so
Frostline stores every timestamp as an ISO 8601 UTC string
(``2026-12-26T04:30:00Z``) and every calendar date as ``YYYY-MM-DD``.
Operators convert at the edge; the database never guesses.
"""

from __future__ import annotations

import calendar
import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone

from frostline.errors import ValidationError
from frostline.sql_identifiers import sql_identifier

UTC = timezone.utc

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def format_ts(moment: datetime) -> str:
    """Format an aware datetime as a stored UTC timestamp string."""
    if moment.tzinfo is None:
        raise ValidationError("timestamp must be timezone-aware to store")
    return moment.astimezone(UTC).strftime(ISO_FORMAT)


def now_ts() -> str:
    """Current UTC time as a stored timestamp string."""
    return format_ts(utcnow())


def creation_stamps(created: str, actor: str) -> tuple[str, str, str, str]:
    """Insert values for created_at/by plus updated_at/by at creation."""
    return created, actor, created, actor


def insert_stamped(
    conn: sqlite3.Connection,
    table: str,
    fields: Sequence[str],
    values: Sequence[object],
    *,
    stamp: str,
    actor: str,
) -> None:
    """Insert one row, appending the creation stamps to its fields.

    ``fields`` and ``values`` line up in order; created_at/by and
    updated_at/by follow them, all from the one ``stamp``/``actor``
    pair, so a new row is never born already updated by someone
    else. Table and field names are the caller's own literals,
    never operator input; every value stays a bound parameter.
    """
    checked_table = sql_identifier(table, field="table")
    checked_fields = [sql_identifier(name, field="field") for name in fields]
    columns = ", ".join((*checked_fields, "created_at", "created_by", "updated_at", "updated_by"))
    placeholders = ", ".join("?" for _ in range(len(fields) + 4))
    conn.execute(
        f"INSERT INTO {checked_table} ({columns}) VALUES ({placeholders})",  # noqa: S608
        (*values, *creation_stamps(stamp, actor)),
    )


def _calendar_date(cleaned: str) -> date:
    """Parse a ``YYYY-MM-DD`` calendar date, and no other shape.

    ``date.fromisoformat`` grew extra shapes in Python 3.11 (the
    compact ``YYYYMMDD`` form, week dates), so the shape is checked
    here first: the same operator input is accepted or rejected the
    same way on every supported Python, and only the dashed form
    the program itself writes is a date.
    """
    digits = cleaned[:4] + cleaned[5:7] + cleaned[8:]
    if len(cleaned) != 10 or cleaned[4] != "-" or cleaned[7] != "-" or not digits.isdigit():
        raise ValueError(f"not a YYYY-MM-DD date: {cleaned!r}")
    return date.fromisoformat(cleaned)


def parse_ts(text: str, *, field: str = "timestamp") -> datetime:
    """Parse a stored or operator-supplied timestamp into aware UTC.

    Accepts the stored ``...Z`` form, offsets such as ``+02:00``, and a
    bare ``YYYY-MM-DD`` date (taken as midnight UTC); no other date
    shape is accepted, on any Python version. Naive datetimes are
    rejected: silently assuming a zone is how excursion logs go
    wrong.
    """
    cleaned = text.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if "T" not in cleaned and " " not in cleaned:
        try:
            only_date = _calendar_date(cleaned)
        except ValueError:
            raise ValidationError(
                f"{field} must be an ISO 8601 timestamp like 2026-12-26T04:30:00Z, got {text!r}"
            ) from None
        return datetime(only_date.year, only_date.month, only_date.day, tzinfo=UTC)
    # The date part of a full timestamp is held to the same dashed
    # shape, so a compact or week date cannot slip in with a time
    # attached on newer Pythons either.
    try:
        _calendar_date(cleaned[:10])
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO 8601 timestamp like 2026-12-26T04:30:00Z, got {text!r}"
        ) from None
    if len(cleaned) <= 10 or cleaned[10] not in "T ":
        raise ValidationError(
            f"{field} must be an ISO 8601 timestamp like 2026-12-26T04:30:00Z, got {text!r}"
        )
    candidate = cleaned.replace("Z", "+00:00") if cleaned.endswith("Z") else cleaned
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO 8601 timestamp like 2026-12-26T04:30:00Z, got {text!r}"
        ) from None
    if parsed.tzinfo is None:
        raise ValidationError(
            f"{field} must include a timezone (for example a trailing Z), got {text!r}"
        )
    return parsed.astimezone(UTC)


def normalize_ts(text: str, *, field: str = "timestamp") -> str:
    """Parse then re-format a timestamp into the stored UTC form."""
    return format_ts(parse_ts(text, field=field))


# Sensor clocks drift, but not by days. Evidence timestamps further
# than this ahead of the warehouse clock are rejected rather than
# stored, so one misconfigured probe cannot poison excursion state
# (a far-future out-of-band reading would otherwise open an excursion
# and make every real reading after it "historical").
MAX_CLOCK_SKEW = timedelta(minutes=15)


def require_not_future(text: str, *, field: str = "timestamp") -> str:
    """Normalize a timestamp, rejecting implausibly future values."""
    moment = parse_ts(text, field=field)
    if moment > utcnow() + MAX_CLOCK_SKEW:
        raise ValidationError(
            f"{field} {format_ts(moment)} is in the future; readings may be at most "
            f"{int(MAX_CLOCK_SKEW.total_seconds() // 60)} minutes ahead of the "
            "warehouse clock (check the sensor clock)"
        )
    return format_ts(moment)


def clean_ts(value: object, *, field: str, not_future: bool = False) -> str:
    """Normalize an operator timestamp, rejecting hostile types typed.

    The one guard every domain shares: a falsy or non-string value
    is never silently "now" or "unset", because that would stamp a
    record with a moment the operator never named.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a UTC ISO timestamp, got {value!r}")
    if not_future:
        return require_not_future(value, field=field)
    return normalize_ts(value, field=field)


def moment_or_now(value: str | None, *, field: str) -> str:
    """An operator moment: ``None`` means now, anything else is judged."""
    if value is None:
        return now_ts()
    return clean_ts(value, field=field, not_future=True)


def planned_moment(value: str | None, *, field: str) -> str:
    """An optional planned moment: ``None`` stays unset (``""``)."""
    if value is None:
        return ""
    return clean_ts(value, field=field)


def parse_date(text: str, *, field: str = "date") -> date:
    """Parse a ``YYYY-MM-DD`` calendar date; no other shape is accepted."""
    cleaned = text.strip()
    try:
        return _calendar_date(cleaned)
    except ValueError:
        raise ValidationError(f"{field} must be a date like 2026-12-26, got {text!r}") from None


def format_date(day: date) -> str:
    return day.isoformat()


def month_bounds(month: str) -> tuple[date, date]:
    """Parse ``YYYY-MM`` into its first and last calendar days."""
    if not isinstance(month, str):
        raise ValidationError(f"month must be YYYY-MM, got {month!r}")
    parts = month.strip().split("-")
    if len(parts) != 2 or len(parts[0]) != 4 or len(parts[1]) != 2:
        raise ValidationError(f"month must be YYYY-MM, got {month!r}")
    try:
        year, month_number = int(parts[0]), int(parts[1])
        last_day = calendar.monthrange(year, month_number)[1]
        return date(year, month_number, 1), date(year, month_number, last_day)
    except (ValueError, calendar.IllegalMonthError) as exc:
        raise ValidationError(f"month must be YYYY-MM, got {month!r}") from exc


def today_utc() -> date:
    return utcnow().date()


def add_days(day: date, days: int) -> date:
    return day + timedelta(days=days)


def days_between(start: date, end: date) -> int:
    """Whole days from ``start`` to ``end``; negative if end is earlier."""
    return (end - start).days


def minutes_between(start: datetime, end: datetime) -> int:
    """Whole minutes from ``start`` to ``end``, truncating toward zero."""
    delta = end - start
    seconds = int(delta.total_seconds())
    if seconds >= 0:
        return seconds // 60
    return -((-seconds) // 60)


def date_range(start: date, end: date) -> list[date]:
    """Every date from ``start`` through ``end`` inclusive."""
    if end < start:
        raise ValidationError(f"date range end {end} is before start {start}")
    span = (end - start).days
    return [start + timedelta(days=offset) for offset in range(span + 1)]
