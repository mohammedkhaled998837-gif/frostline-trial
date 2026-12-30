"""Listed-window helpers for dock door blackout windows.

Split seam from :mod:`frostline.blackout_common` (the shared
window judgement crossed the size cap); that module re-exports
everything here, and maintenance windows share the same listing
shape, so the helpers stay domain-neutral. List filters are
judged before any stored row is presented, listed windows are
judged door by door, and only the kept page is handed back.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from frostline.blackout_presentation import _clean_moment
from frostline.errors import ValidationError
from frostline.validation import require_choice, require_code, require_pagination


def _judge_listed_windows(
    conn: sqlite3.Connection,
    shown: list[dict[str, Any]],
    judge_set: Callable[[list[dict[str, Any]]], None],
    require_door: Callable[..., None] | None = None,
) -> None:
    """Judge listed windows door by door, in first-seen door order.

    Maintenance additionally requires each door to be real;
    blackouts judge the set alone. Judging and requiring stay
    interleaved per door, so the first failure reported matches
    the order each domain used before.
    """
    by_door: dict[str, list[dict[str, Any]]] = {}
    for window in shown:
        by_door.setdefault(window["door_code"], []).append(window)
    for door, windows in by_door.items():
        judge_set(windows)
        if require_door is not None:
            require_door(conn, door, for_write=False)


def _clean_window_list_filters(
    *,
    door_code: str | None,
    status: str | None,
    statuses: tuple[str, ...],
    status_field: str,
    since: str | None,
    until: str | None,
    limit: int,
    offset: int,
) -> tuple[str | None, str | None, str | None, str | None]:
    """List filters judged before any stored row is presented."""
    require_pagination(limit, offset)
    cleaned_door = require_code(door_code, field="door code") if door_code is not None else None
    cleaned_status = (
        require_choice(status, statuses, field=status_field) if status is not None else None
    )
    cleaned_since = _clean_moment(since, field="since") if since is not None else None
    cleaned_until = _clean_moment(until, field="until") if until is not None else None
    if cleaned_since is not None and cleaned_until is not None and cleaned_until <= cleaned_since:
        raise ValidationError(f"until {cleaned_until} must be after since {cleaned_since}")
    return cleaned_door, cleaned_status, cleaned_since, cleaned_until


def _kept_windows(
    shown: list[dict[str, Any]],
    filters: tuple[str | None, str | None, str | None, str | None],
    *,
    limit: int,
    offset: int,
) -> list[dict[str, Any]]:
    cleaned_door, cleaned_status, cleaned_since, cleaned_until = filters
    kept = [
        window
        for window in shown
        if (cleaned_door is None or window["door_code"] == cleaned_door)
        and (cleaned_status is None or window["status"] == cleaned_status)
        and (cleaned_until is None or window["starts_at"] < cleaned_until)
        and (cleaned_since is None or window["ends_at"] > cleaned_since)
    ]
    return kept[offset : offset + limit]
