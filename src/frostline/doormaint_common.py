"""Cleaning and presentation for planned dock door maintenance windows.

Every stored row is judged fail-closed before it is shown or acted
on: canonical door code, window, work, contractor, work order,
actors, and stamps, with the closing stamps agreeing with the last
update (closing stamps both in one write, and a closed window
cannot change afterwards). Scheduled windows on one door are also
judged as a set -- two overlapping scheduled windows are incoherent,
because scheduling refuses that shape and only a hand-restored row
can make it.
"""

from __future__ import annotations

import sqlite3
from functools import partial

from frostline.blackout_common import (
    _clean_door_id,
    _clean_door_window,
    _door_window_fields,
    _judge_blocking,
    _judge_closing_stamps,
    _present_door_window,
)
from frostline.errors import DatabaseError
from frostline.validation import clean_collapsed_text, require_code

MAX_WORK = 200
MAX_CONTRACTOR = 120
MAX_WINDOW_DAYS = 92
STATUSES: tuple[str, ...] = ("scheduled", "completed", "cancelled")
FIELDS = _door_window_fields(
    "work", "contractor", "work_order", at_field="closed_at", by_field="closed_by"
)

__all__ = [
    "FIELDS",
    "MAX_CONTRACTOR",
    "MAX_WINDOW_DAYS",
    "MAX_WORK",
    "STATUSES",
]


def _clean_work(value: str) -> str:
    return clean_collapsed_text(value, field="maintenance work", maximum=MAX_WORK, required=True)


def _clean_contractor(value: str | None) -> str:
    if value is None:
        return ""
    return clean_collapsed_text(value, field="contractor", maximum=MAX_CONTRACTOR, required=False)


def _clean_work_order(value: str | None) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    return require_code(value, field="work order")


# The maintenance register's bindings of the shared door-window
# helpers in ``blackout_common``.
_clean_window = partial(_clean_door_window, label="maintenance", days=MAX_WINDOW_DAYS)
_clean_id = partial(_clean_door_id, label="maintenance window id")


def _incoherent(row: sqlite3.Row, reason: str) -> DatabaseError:
    return DatabaseError(f"dock door maintenance window row {row['id']} is incoherent: {reason}")


_judge_stamps = partial(_judge_closing_stamps, incoherent=_incoherent, at_field="closed_at")
_present = partial(
    _present_door_window,
    statuses=STATUSES,
    fields=FIELDS,
    label="maintenance",
    incoherent=_incoherent,
    extra_checks=(
        ("work", _clean_work),
        ("contractor", _clean_contractor),
        ("work_order", _clean_work_order),
    ),
    clean_window=_clean_window,
    judge_stamps=_judge_stamps,
    judge_id=True,
)


# Scheduled windows on one door must not overlap each other.
_judge_door_set = partial(_judge_blocking, "scheduled", "dock door maintenance window", "window")
