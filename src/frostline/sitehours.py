"""Site time zones and opening hours: when is a warehouse open?

Each site that publishes hours has a profile pinning its site code
to an IANA time zone (``Africa/Cairo``, ``Europe/Berlin``) and one
opening window per weekday it trades, read as local wall-clock
time in that zone; a weekday with no window is closed. Windows
are half-open -- open at the opening minute, closed again at the
closing minute -- and a close earlier than the open runs overnight
into the next local day, so a 22:00-06:00 night shift belongs to
the weekday it starts on. ``00:00``-``24:00`` is a full day.

The profile zone is authoritative for these checks: it defaults
from the site register at creation, but the two are then
independent, so neither silently moves the other. When the
register is present a profile needs a site that exists.
:func:`check_open` converts a UTC instant into the site's zone
(daylight-saving included) and reports when the answer flips.
Holiday closures live in the holiday calendar; this module
answers the weekly pattern only.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import DatabaseError, NotFoundError, ValidationError
from frostline.schema_common import tables_present
from frostline.sitehours_common import (
    MAX_NOTE,
    WEEKDAYS,
    _clean_actor,
    _clean_note,
    _clean_timezone,
    _clean_window,
    _minutes,
    _present_profile,
    _present_window,
    parse_time,
    parse_weekday,
)
from frostline.sitehours_schema import require_sitehours_schema
from frostline.sites_common import require_site
from frostline.timeutil import format_ts, now_ts, parse_ts, utcnow
from frostline.validation import require_code, require_pagination

UTC = timezone.utc

_PROFILE_SELECT = "SELECT * FROM site_hours_profiles"
_HOURS_SELECT = "SELECT * FROM site_opening_hours"
_audit = audit.entity_recorder("site_hours", "site_hours")

__all__ = [  # noqa: RUF022 - grouped by profile, then the weekly pattern
    "MAX_NOTE",
    "WEEKDAYS",
    "set_timezone",
    "get_hours",
    "list_profiles",
    "delete_profile",
    "set_day",
    "close_day",
    "check_open",
    "parse_weekday",
    "parse_time",
]


def _clean_site(conn: sqlite3.Connection, site_code: str) -> str:
    """Canonical site code; a named site must exist when the register does."""
    cleaned = require_code(site_code, field="site code")
    if tables_present(conn, ("sites",)):
        require_site(conn, cleaned)
    return cleaned


def _profile_row(conn: sqlite3.Connection, site_code: str) -> sqlite3.Row:
    # NOCASE so a lower-case twin row is judged, not silently skipped.
    rows = fetch_all(conn, f"{_PROFILE_SELECT} WHERE site_code = ? COLLATE NOCASE", (site_code,))
    if not rows:
        raise NotFoundError("site hours profile", site_code)
    if len(rows) > 1:
        raise DatabaseError(f"site hours profile for {site_code} is incoherent: duplicate profiles")
    return rows[0]


def _windows(conn: sqlite3.Connection, site_code: str) -> dict[int, dict[str, Any]]:
    windows: dict[int, dict[str, Any]] = {}
    rows = fetch_all(
        conn,
        f"{_HOURS_SELECT} WHERE site_code = ? COLLATE NOCASE ORDER BY weekday",
        (site_code,),
    )
    for row in rows:
        shown = _present_window(row)
        if shown["weekday"] in windows:
            raise DatabaseError(
                f"site opening hours for {site_code} are incoherent: two windows for {shown['day']}"
            )
        windows[int(shown["weekday"])] = shown
    return windows


def _week(windows: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    closed = {"closed": True, "opens_at": None, "closes_at": None, "overnight": False}
    return [
        windows.get(weekday, {"weekday": weekday, "day": WEEKDAYS[weekday], **closed})
        for weekday in range(7)
    ]


def _shown(conn: sqlite3.Connection, profile: dict[str, Any]) -> dict[str, Any]:
    windows = _windows(conn, str(profile["site_code"]))
    return {**profile, "open_days": len(windows), "days": _week(windows)}


def set_timezone(
    conn: sqlite3.Connection,
    site_code: str,
    timezone: str | None = None,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a site's hours profile, or move its time zone / note.

    No ``timezone`` defaults a new profile to the register's zone
    (UTC without one) and keeps an existing zone; re-setting the
    same values changes nothing and writes no audit entry.
    """
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    cleaned_actor = _clean_actor(actor)
    cleaned_note = _clean_note(note) if note is not None else None
    with transaction(conn):
        found = fetch_all(conn, f"{_PROFILE_SELECT} WHERE site_code = ? COLLATE NOCASE", (site,))
        if len(found) > 1:
            raise DatabaseError(f"site hours profile for {site} is incoherent: duplicate profiles")
        existing = found[0] if found else None
        if existing is None:
            if _windows(conn, site):
                raise DatabaseError(
                    f"site opening hours for {site} are incoherent: windows exist without a profile"
                )
            if timezone is not None:
                zone = _clean_timezone(timezone)
            elif tables_present(conn, ("sites",)):
                zone = _clean_timezone(str(require_site(conn, site)["timezone"]))
            else:
                zone = "UTC"
            stamp = now_ts()
            conn.execute(
                "INSERT INTO site_hours_profiles (site_code, timezone, note, created_at, "
                "created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (site, zone, cleaned_note or "", stamp, cleaned_actor, stamp, cleaned_actor),
            )
            _audit(conn, cleaned_actor, "timezone_set", site, {"created": True, "timezone": zone})
            profile = _present_profile(_profile_row(conn, site))
            return {**_shown(conn, profile), "changed": ["timezone"]}
        current = _present_profile(existing)
        updates: dict[str, str] = {}
        if timezone is not None:
            updates["timezone"] = _clean_timezone(timezone)
        if cleaned_note is not None:
            updates["note"] = cleaned_note
        changed = [field for field, value in updates.items() if value != current[field]]
        if not changed:
            return {**_shown(conn, current), "changed": []}
        final = {**current, **{field: updates[field] for field in changed}}
        conn.execute(
            "UPDATE site_hours_profiles SET timezone = ?, note = ?, updated_at = ?, "
            "updated_by = ? WHERE id = ?",
            (final["timezone"], final["note"], now_ts(), cleaned_actor, current["id"]),
        )
        detail = {
            "created": False,
            "changed": changed,
            "from": {field: current[field] for field in changed},
            "to": {field: final[field] for field in changed},
        }
        _audit(conn, cleaned_actor, "timezone_set", site, detail)
        profile = _present_profile(_profile_row(conn, site))
    return {**_shown(conn, profile), "changed": changed}


def get_hours(conn: sqlite3.Connection, site_code: str) -> dict[str, Any]:
    """A site's profile with all seven weekdays, closed days included."""
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    return _shown(conn, _present_profile(_profile_row(conn, site)))


def list_profiles(
    conn: sqlite3.Connection, *, limit: int = 500, offset: int = 0
) -> list[dict[str, Any]]:
    """Every published profile with its open-day count, by site code."""
    require_sitehours_schema(conn)
    require_pagination(limit, offset)
    rows = fetch_all(
        conn, f"{_PROFILE_SELECT} ORDER BY site_code LIMIT ? OFFSET ?", (limit, offset)
    )
    listed = []
    for row in rows:
        profile = _present_profile(row)
        listed.append({**profile, "open_days": len(_windows(conn, str(profile["site_code"])))})
    return listed


def delete_profile(
    conn: sqlite3.Connection, site_code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Remove a site's profile and its whole weekly pattern."""
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        current = _present_profile(_profile_row(conn, site))
        windows = _windows(conn, site)
        conn.execute("DELETE FROM site_opening_hours WHERE site_code = ? COLLATE NOCASE", (site,))
        conn.execute("DELETE FROM site_hours_profiles WHERE id = ?", (current["id"],))
        detail = {"timezone": current["timezone"], "open_days": len(windows)}
        _audit(conn, cleaned_actor, "profile_deleted", site, detail)
    return {"deleted": True, "site_code": site, **detail}


def set_day(
    conn: sqlite3.Connection,
    site_code: str,
    weekday: str | int,
    opens_at: str,
    closes_at: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Publish one weekday's window, replacing any already there.

    The profile must exist first, so the zone is never a default.
    """
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    day = parse_weekday(weekday)
    opens, closes = _clean_window(opens_at, closes_at)
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        _present_profile(_profile_row(conn, site))
        _windows(conn, site)  # judge every stored window before writing
        existing = fetch_one(
            conn, f"{_HOURS_SELECT} WHERE site_code = ? AND weekday = ?", (site, day)
        )
        if existing is not None:
            current = _present_window(existing)
            if current["opens_at"] == opens and current["closes_at"] == closes:
                return {**current, "site_code": site, "changed": []}
            conn.execute(
                "UPDATE site_opening_hours SET opens_at = ?, closes_at = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?",
                (opens, closes, now_ts(), cleaned_actor, int(existing["id"])),
            )
            detail: dict[str, Any] = {
                "weekday": WEEKDAYS[day],
                "to": {"opens_at": opens, "closes_at": closes},
                "from": {"opens_at": current["opens_at"], "closes_at": current["closes_at"]},
            }
        else:
            stamp = now_ts()
            conn.execute(
                "INSERT INTO site_opening_hours (site_code, weekday, opens_at, closes_at, "
                "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (site, day, opens, closes, stamp, cleaned_actor, stamp, cleaned_actor),
            )
            detail = {"weekday": WEEKDAYS[day], "opens_at": opens, "closes_at": closes}
        _audit(conn, cleaned_actor, "day_set", site, detail)
        shown = _windows(conn, site)[day]
    return {**shown, "site_code": site, "changed": ["opens_at", "closes_at"]}


def close_day(
    conn: sqlite3.Connection, site_code: str, weekday: str | int, *, actor: str | None = None
) -> dict[str, Any]:
    """Close one weekday outright; closing a closed day changes nothing."""
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    day = parse_weekday(weekday)
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        _present_profile(_profile_row(conn, site))
        _windows(conn, site)  # judge every stored window before writing
        existing = fetch_one(
            conn, f"{_HOURS_SELECT} WHERE site_code = ? AND weekday = ?", (site, day)
        )
        if existing is None:
            return {**_week({})[day], "site_code": site, "changed": []}
        current = _present_window(existing)
        conn.execute("DELETE FROM site_opening_hours WHERE id = ?", (int(existing["id"]),))
        detail = {
            "weekday": WEEKDAYS[day],
            "opens_at": current["opens_at"],
            "closes_at": current["closes_at"],
        }
        _audit(conn, cleaned_actor, "day_closed", site, detail)
    return {**_week({})[day], "site_code": site, "changed": ["opens_at", "closes_at"]}


def _open_at(windows: dict[int, dict[str, Any]], local: datetime) -> dict[str, Any] | None:
    """The window covering a local moment, including overnight spill."""
    minute = local.hour * 60 + local.minute
    today = windows.get(local.weekday())
    if today is not None:
        opens, closes = _minutes(str(today["opens_at"])), _minutes(str(today["closes_at"]))
        if opens <= minute and ((closes > opens and minute < closes) or closes < opens):
            return today
    yesterday = windows.get((local.weekday() - 1) % 7)
    if yesterday is not None:
        opens, closes = _minutes(str(yesterday["opens_at"])), _minutes(str(yesterday["closes_at"]))
        if closes < opens and minute < closes:
            return yesterday
    return None


def _next_change(
    windows: dict[int, dict[str, Any]], zone: ZoneInfo, moment: datetime, *, is_open: bool
) -> datetime | None:
    """First minute after ``moment`` where the answer flips (or None).

    Scanned in UTC minutes over eight days, so daylight-saving
    jumps and overnight windows need no special cases.
    """
    try:
        cursor = moment.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(8 * 24 * 60):
            if (_open_at(windows, cursor.astimezone(zone)) is not None) != is_open:
                return cursor
            cursor += timedelta(minutes=1)
    except OverflowError:
        return None  # the flip is past the end of the calendar
    return None


def check_open(
    conn: sqlite3.Connection, site_code: str, instant: str | datetime | None = None
) -> dict[str, Any]:
    """Whether a site is open at an instant, in its own time zone.

    ``instant`` is a UTC ISO timestamp, an aware datetime, or
    ``None`` for now; a naive datetime is refused, not guessed at.
    """
    require_sitehours_schema(conn)
    site = _clean_site(conn, site_code)
    profile = _present_profile(_profile_row(conn, site))
    windows = _windows(conn, site)
    if instant is None:
        moment = utcnow()
    elif isinstance(instant, datetime):
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValidationError("instant must include a timezone, got a naive datetime")
        try:
            moment = instant.astimezone(UTC)
        except OverflowError as exc:
            raise ValidationError(f"instant {instant!r} is outside the calendar") from exc
    elif isinstance(instant, str):
        try:
            moment = parse_ts(instant, field="instant")
        except OverflowError as exc:
            raise ValidationError(f"instant {instant!r} is outside the calendar") from exc
    else:
        raise ValidationError(f"instant must be a UTC ISO timestamp, got {instant!r}")
    try:
        zone = ZoneInfo(str(profile["timezone"]))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise DatabaseError(
            f"site hours profile for {site} is incoherent: "
            f"timezone {profile['timezone']!r} is unknown"
        ) from exc
    try:
        local = moment.astimezone(zone)
    except OverflowError as exc:
        raise ValidationError(
            f"instant {format_ts(moment)} is outside the calendar in {profile['timezone']}"
        ) from exc
    window = _open_at(windows, local)
    change = _next_change(windows, zone, moment, is_open=window is not None)
    return {
        "site_code": site,
        "timezone": profile["timezone"],
        "open": window is not None,
        "instant_utc": format_ts(moment),
        "local_time": local.isoformat(timespec="seconds"),
        "local_date": local.date().isoformat(),
        "weekday": WEEKDAYS[local.weekday()],
        "window": window,
        "next_change_utc": format_ts(change) if change is not None else None,
        "next_change_local": (
            change.astimezone(zone).isoformat(timespec="seconds") if change else None
        ),
        "next_change_to": ("closed" if window is not None else "open") if change else None,
    }
