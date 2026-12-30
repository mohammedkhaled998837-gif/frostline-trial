"""Cleaning and presentation for dock door blackout windows.

Every stored row is judged fail-closed before it is shown or
acted on: canonical door code, window, reason, actors, and stamps,
with the cancellation stamps agreeing with the last update (a
cancel stamps both in one write, and a cancelled blackout cannot
change afterwards). Active windows on one door are also judged as
a set -- two overlapping active blackouts are incoherent, because
creation refuses that shape and only a hand-restored row can make
it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from itertools import pairwise
from typing import Any

from frostline.db import fetch_all
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidaypack_common import clean_actor
from frostline.schema_common import tables_present
from frostline.timeutil import normalize_ts, parse_ts
from frostline.validation import require_code

__all__ = [
    "FIELDS",
    "MAX_REASON",
    "MAX_WINDOW_DAYS",
    "STATUSES",
]

_MAX_ID = 2**63 - 1
_Windows = list[dict[str, Any]]
_Present = Callable[[sqlite3.Row], dict[str, Any]]
_JudgeSet = Callable[[_Windows], None]
_DoorWindows = Callable[[sqlite3.Connection, str], _Windows]
_Incoherent = Callable[[sqlite3.Row, str], DatabaseError]
_ListFilters = tuple[str | None, str | None, str | None, str | None, int, int]


def _judge_blocking(status: str, label: str, noun: str, windows: _Windows) -> None:
    """Blocking windows on one door must not overlap each other."""
    blocking = sorted(
        (window for window in windows if window["status"] == status),
        key=lambda window: (window["starts_at"], window["ends_at"], window["id"]),
    )
    for earlier, later in pairwise(blocking):
        if later["starts_at"] < earlier["ends_at"]:
            raise DatabaseError(
                f"{label} row {later['id']} is incoherent: it overlaps "
                f"{status} {noun} {earlier['id']} on door {later['door_code']}"
            )


# Active blackouts on one door must not overlap each other.
_judge_door_set = partial(_judge_blocking, "active", "dock door blackout", "blackout")


def _require_register_door(
    conn: sqlite3.Connection, door_code: str, *, for_write: bool, takes_no_new: str
) -> None:
    """When the door register exists, the door must be real.

    A retired door takes no new windows; reads still answer for
    it, because its recorded windows are history an operator may
    need to see. Shared by blackouts and maintenance windows;
    ``takes_no_new`` carries each domain's retired wording.
    """
    if not tables_present(conn, ("dock_doors",)):
        return
    rows = conn.execute(
        "SELECT code, status FROM dock_doors WHERE code = ? COLLATE NOCASE", (door_code,)
    ).fetchall()
    if not rows:
        raise NotFoundError("dock door", door_code)
    if len(rows) > 1:
        raise DatabaseError(f"dock door {door_code} is incoherent: duplicate identity rows")
    status = rows[0]["status"]
    if status not in ("active", "maintenance", "retired"):
        raise DatabaseError(f"dock door {door_code} is incoherent: unknown status {status!r}")
    if for_write and status == "retired":
        raise StateError(f"dock door {door_code} is retired and {takes_no_new}")


def _door_windows_for(select: str, present: _Present, judge: _JudgeSet) -> _DoorWindows:
    """Every window on one door, presented and judged as a set."""

    def windows(conn: sqlite3.Connection, door_code: str) -> _Windows:
        query = f"{select} WHERE door_code = ? COLLATE NOCASE ORDER BY starts_at, ends_at, id"
        rows = conn.execute(query, (door_code,)).fetchall()
        shown = [present(row) for row in rows]
        judge(shown)
        return shown

    return windows


_FIELD_HEAD = ("door_code", "starts_at", "ends_at")
_FIELD_TAIL = ("status", "created_at", "created_by", "updated_at", "updated_by")


def _door_window_fields(*domain: str, at_field: str, by_field: str) -> tuple[str, ...]:
    """Presented fields: door, window, domain story, stamps."""
    return (*_FIELD_HEAD, *domain, *_FIELD_TAIL, at_field, by_field)


_WINDOW_SUBJECTS = {"blackout": "a dock door blackout", "maintenance": "dock door maintenance"}


def _clean_door_window(start: str, end: str, *, label: str, days: int) -> tuple[str, str]:
    """One door window, cleaned; each register names its own cap."""
    cleaned_start = _clean_moment(start, field=f"{label} start")
    cleaned_end = _clean_moment(end, field=f"{label} end")
    if cleaned_end <= cleaned_start:
        raise ValidationError(
            f"{label} end {cleaned_end} must be after {label} start {cleaned_start}"
        )
    if parse_ts(cleaned_end) - parse_ts(cleaned_start) > timedelta(days=days):
        raise ValidationError(f"{_WINDOW_SUBJECTS[label]} cannot exceed {days} days")
    return cleaned_start, cleaned_end


def _clean_door_id(value: int, *, label: str) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_ID:
        raise ValidationError(f"{label} must be a positive integer, got {value!r}")
    return value


# Closing-stamp stories by stamp field: open status, noun, the
# open-carries-stamps message, and whether open stamps must be
# exactly empty (maintenance) rather than merely absent (blackout).
_CLOSING_STORIES = {
    "cancelled_at": (
        "active",
        "cancellation",
        "an active blackout carries cancellation stamps",
        False,
    ),
    "closed_at": ("scheduled", "closing", "a scheduled window carries closing stamps", True),
}


def _judge_closing_stamps(row: sqlite3.Row, incoherent: _Incoherent, at_field: str) -> None:
    """Closing stamps agreeing with the last update (one write)."""
    open_status, noun, open_message, strict_empty = _CLOSING_STORIES[at_field]
    by_field = at_field.replace("_at", "_by")
    stamps = _judge_creation_stamps(row, incoherent)
    if row["status"] == open_status:
        carried = bool(row[at_field] or row[by_field])
        if strict_empty:
            carried = row[at_field] != "" or row[by_field] != ""
        if carried:
            raise incoherent(row, open_message)
        return
    closed = row[at_field]
    if not isinstance(closed, str) or normalize_ts(closed, field=at_field) != closed:
        raise incoherent(row, f"{at_field} is not canonical")
    if closed < stamps["created_at"]:
        raise incoherent(row, f"{at_field} is before created_at")
    if not row[by_field] or clean_actor(row[by_field]) != row[by_field]:
        raise incoherent(row, f"{by_field} is not canonical")
    if closed != stamps["updated_at"] or row[by_field] != row["updated_by"]:
        raise incoherent(row, f"{noun} stamps disagree with the last update")


def _present_door_window(
    row: sqlite3.Row,
    *,
    statuses: tuple[str, ...],
    fields: tuple[str, ...],
    label: str,
    incoherent: _Incoherent,
    extra_checks: tuple[tuple[str, Callable[[Any], Any]], ...],
    clean_window: Callable[[str, str], tuple[str, str]],
    judge_stamps: Callable[[sqlite3.Row], None],
    judge_id: bool = False,
) -> dict[str, Any]:
    """One stored door window, judged fail-closed before shown.

    Fields are all cleaned before any is compared with the stored
    value; maintenance also judges the stored id, blackouts not.
    """
    try:
        if judge_id and (type(row["id"]) is not int or not 1 <= row["id"] <= _MAX_ID):
            raise incoherent(row, "id is not a positive integer")
        if row["status"] not in statuses:
            raise incoherent(row, f"unknown status {row['status']!r}")
        checks = (
            ("door_code", require_code(row["door_code"], field="door code")),
            ("starts_at", _clean_moment(row["starts_at"], field=f"{label} start")),
            ("ends_at", _clean_moment(row["ends_at"], field=f"{label} end")),
            *((field, clean(row[field])) for field, clean in extra_checks),
        )
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise incoherent(row, f"{field} is not canonical")
        clean_window(row["starts_at"], row["ends_at"])
        judge_stamps(row)
    except (ValidationError, OverflowError) as exc:
        raise incoherent(row, str(exc)) from None
    return {"id": int(row["id"]), **{field: row[field] for field in fields}}


def _lister(  # noqa: PLR0917 - bound lister mirrors the register shape
    select: str,
    present: _Present,
    judge: _JudgeSet,
    statuses: tuple[str, ...],
    field: str,
    require: Callable[..., None] | None = None,
) -> Callable[[sqlite3.Connection, _ListFilters], _Windows]:
    """One register's listing, bound to its presentation.

    Filters (door, status, since, until, limit, offset) are judged
    before any stored row is presented; listed windows are judged
    as door sets, then the kept page is handed back.
    """

    def listed(conn: sqlite3.Connection, filters: _ListFilters) -> _Windows:
        door_code, status, since, until, limit, offset = filters
        cleaned = _clean_window_list_filters(
            door_code=door_code,
            status=status,
            statuses=statuses,
            status_field=field,
            since=since,
            until=until,
            limit=limit,
            offset=offset,
        )
        rows = fetch_all(conn, f"{select} ORDER BY starts_at, ends_at, door_code, id", ())
        shown = [present(row) for row in rows]
        _judge_listed_windows(conn, shown, judge, require)
        return _kept_windows(shown, cleaned, limit=limit, offset=offset)

    return listed


def _clashes_in(windows: _Windows, start: str, end: str, status: str, exclude_id: int) -> _Windows:
    """Blocking windows overlapping a half-open proposed window."""
    return [
        window
        for window in windows
        if window["status"] == status
        and window["id"] != exclude_id
        and window["starts_at"] < end
        and window["ends_at"] > start
    ]


_CLASH_PHRASES = {"reason": "is already blacked out", "work": "already has maintenance"}


def _refuse_clash(  # noqa: PLR0917 - bound refusal mirrors the clash call shape
    clashes: Callable[..., _Windows],
    refuse_booked: Callable[..., _Windows],
    detail: str,
    conn: sqlite3.Connection,
    door_code: str,
    start: str,
    end: str,
    *,
    exclude_id: int = 0,
    allow_booked: bool,
) -> _Windows:
    """Refuse overlapping windows; report (or refuse) bookings."""
    found = clashes(conn, door_code, start, end, exclude_id=exclude_id)
    if found:
        first = found[0]
        raise ConflictError(
            f"dock door {door_code} {_CLASH_PHRASES[detail]} from {first['starts_at']} "
            f"to {first['ends_at']} ({first[detail]})"
        )
    return refuse_booked(conn, door_code, start, end, allow_booked=allow_booked)


def _update_clash_judge(
    require_door: Callable[..., None],
    refuse_clashes: Callable[..., list[dict[str, Any]]],
    appointment_clashes: Callable[..., list[dict[str, Any]]],
    *,
    require_door_when_unmoved: bool,
) -> Callable[..., list[dict[str, Any]]]:
    """One domain's update-clash judgement, bound to its callables.

    The returned judge reports the booked appointments an updated
    window holds. A moved window is re-judged exactly as at
    creation, on a door that still takes new windows. Only a moved
    window is re-judged against bookings: rewording must not
    strand a window recorded over a booked truck with
    ``allow_booked``. The conflicts are still reported, not
    hidden. Maintenance additionally requires the door to be real
    when unmoved; blackouts do not.
    """

    def judge(  # noqa: PLR0917 - bound judge mirrors the update call shape
        conn: sqlite3.Connection,
        door_code: str,
        start: str,
        end: str,
        changed: list[str],
        exclude_id: int,
        allow_booked: bool,
    ) -> list[dict[str, Any]]:
        if "starts_at" in changed or "ends_at" in changed:
            require_door(conn, door_code, for_write=True)
            return refuse_clashes(
                conn, door_code, start, end, exclude_id=exclude_id, allow_booked=allow_booked
            )
        if require_door_when_unmoved:
            require_door(conn, door_code, for_write=False)
        return appointment_clashes(conn, door_code, start, end)

    return judge


def _judge_release_stamps(
    row: sqlite3.Row, incoherent: Callable[[sqlite3.Row, str], DatabaseError]
) -> None:
    """Release stamps of a hold row, agreeing with the last update.

    Shared by the hold registers (credit, quarantine): an active
    hold carries no release stamps, and releasing stamps the
    release and the update in one write, so a released hold's two
    stories must agree exactly. Creation stamps are judged first
    by ``_judge_creation_stamps``; this covers the release half.
    """
    stamps = _judge_creation_stamps(row, incoherent)
    if row["status"] == "active":
        if row["released_at"] != "" or row["released_by"] != "" or row["release_note"] != "":
            raise incoherent(row, "an active hold carries release stamps")
        return
    released = row["released_at"]
    if not isinstance(released, str) or normalize_ts(released, field="released_at") != released:
        raise incoherent(row, "released_at is not canonical")
    if released < stamps["created_at"]:
        raise incoherent(row, "released_at is before created_at")
    if not row["released_by"] or clean_actor(row["released_by"]) != row["released_by"]:
        raise incoherent(row, "released_by is not canonical")
    if released != stamps["updated_at"] or row["released_by"] != row["updated_by"]:
        raise incoherent(row, "release stamps disagree with the last update")


# Blackout cleaning lives in ``blackout_presentation`` and the
# listed-window helpers in ``blackout_windows`` (split for size);
# re-exported here so callers see one blackout common module.
from frostline.blackout_presentation import (  # noqa: E402
    MAX_REASON,
    MAX_WINDOW_DAYS,
    STATUSES,
    _incoherent,
    _judge_creation_stamps,
)
from frostline.blackout_presentation import _clean_moment as _clean_moment  # noqa: E402, PLC0414
from frostline.blackout_presentation import _clean_reason as _clean_reason  # noqa: E402, PLC0414
from frostline.blackout_windows import (  # noqa: E402
    _clean_window_list_filters,
    _judge_listed_windows,
    _kept_windows,
)

# The blackout register's bindings of the shared door-window
# helpers above; maintenance binds its own in
# ``doormaint_common``.
FIELDS = _door_window_fields("reason", at_field="cancelled_at", by_field="cancelled_by")
_clean_window = partial(_clean_door_window, label="blackout", days=MAX_WINDOW_DAYS)
_clean_id = partial(_clean_door_id, label="blackout id")
_judge_stamps = partial(_judge_closing_stamps, incoherent=_incoherent, at_field="cancelled_at")
_present = partial(
    _present_door_window,
    statuses=STATUSES,
    fields=FIELDS,
    label="blackout",
    incoherent=_incoherent,
    extra_checks=(("reason", _clean_reason),),
    clean_window=_clean_window,
    judge_stamps=_judge_stamps,
)
