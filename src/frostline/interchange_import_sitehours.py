"""Site-hours handlers for snapshot import (version 25).

A profile is named by its site code and a window by that code
plus its weekday (0 is Monday), the tables' own unique keys, and
both reconcile normally: publishing new hours replaces a window
outright and closing a day deletes it, so nothing about a row is
terminal. Row shapes are judged canonical, exactly as the
service stores them -- an upper-case site code, an IANA time
zone name, and ``HH:MM`` wall-clock times (``24:00`` as a close
only, a close earlier than the open running overnight) -- so a
restored pattern answers open/closed exactly as the source did.
When the sites register is present a profile's site must already
exist (the sites section restores first), the same rule the
service applies, so a typo cannot publish hours for a site no
register knows. A window needs its profile, restored from the
profiles section or already present, so the zone its times are
read in is never a silent default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import _canonical, _canonical_stamps, _int, _text
from frostline.sitehours import parse_time
from frostline.sitehours_common import _clean_actor, _clean_timezone
from frostline.validation import optional_text, refuse_hostile_text, require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _site_code(row: dict[str, Any]) -> str:
    return _canonical(row, "site_code", require_code(_text(row, "site_code"), field="site code"))


def _require_known_site(imp: _Importer, site_code: str) -> None:
    register = imp.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sites'"
    ).fetchone()
    if register is None:
        return
    found = imp.conn.execute("SELECT id FROM sites WHERE code = ?", (site_code,)).fetchone()
    if found is None:
        raise ValidationError(
            f"site hours profile names site {site_code!r}, which does not exist; "
            "restore the site before its opening hours"
        )


def _profile_row(imp: _Importer, row: dict[str, Any]) -> tuple[Any, ...]:
    site_code = _site_code(row)
    timezone = _text(row, "timezone")
    # The service's own zone judgement: host-dependent keys such as
    # ``localtime`` resolve in ZoneInfo but are not IANA places.
    _canonical(row, "timezone", _clean_timezone(timezone))
    note = _canonical(
        row, "note", optional_text(_text(row, "note"), field="site hours note", max_length=500)
    )
    refuse_hostile_text(note, field="site hours note")
    _require_known_site(imp, site_code)
    stamps = _canonical_stamps(row, f"site hours profile {site_code}", _clean_actor)
    return (site_code, timezone, note, *stamps)


def import_site_hours_profiles(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _profile_row(imp, row)
        existing = imp.conn.execute(
            "SELECT id FROM site_hours_profiles WHERE site_code = ?", (values[0],)
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "site_hours_profiles",
            str(values[0]),
            existing_id,
            insert_sql=(
                "INSERT INTO site_hours_profiles (site_code, timezone, note, "
                "created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE site_hours_profiles SET site_code = ?, timezone = ?, "
                "note = ?, created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("site_hours_profiles", rows, handle)


def _window_row(imp: _Importer, row: dict[str, Any]) -> tuple[Any, ...]:
    site_code = _site_code(row)
    if "weekday" not in row:
        raise ValidationError("weekday is required, got no weekday")
    weekday = _int(row, "weekday")
    if not 0 <= weekday <= 6:
        raise ValidationError(f"weekday must be between 0 and 6, got {weekday}")
    opens = _canonical(row, "opens_at", parse_time(_text(row, "opens_at"), field="opens at"))
    closes = _canonical(
        row,
        "closes_at",
        parse_time(_text(row, "closes_at"), field="closes at", allow_midnight_end=True),
    )
    if opens == closes:
        raise ValidationError(
            f"opening window {opens}-{closes} is empty; use 00:00-24:00 for a full day"
        )
    profile = imp.conn.execute(
        "SELECT id FROM site_hours_profiles WHERE site_code = ?", (site_code,)
    ).fetchone()
    if profile is None:
        raise ValidationError(
            f"site opening hours for {site_code} on {_WEEKDAYS[weekday]} have no "
            "profile; restore the profile before its windows"
        )
    label = f"site opening hours {site_code}/{_WEEKDAYS[weekday]}"
    return (site_code, weekday, opens, closes, *_canonical_stamps(row, label, _clean_actor))


def import_site_opening_hours(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _window_row(imp, row)
        existing = imp.conn.execute(
            "SELECT id FROM site_opening_hours WHERE site_code = ? AND weekday = ?",
            (values[0], values[1]),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "site_opening_hours",
            f"{values[0]}/{_WEEKDAYS[int(values[1])]}",
            existing_id,
            insert_sql=(
                "INSERT INTO site_opening_hours (site_code, weekday, opens_at, "
                "closes_at, created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE site_opening_hours SET site_code = ?, weekday = ?, "
                "opens_at = ?, closes_at = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("site_opening_hours", rows, handle)
