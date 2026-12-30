"""Run-window judging for the scheduled-job ledger.

Split from :mod:`frostline.jobs_runs` at the size seam; the helpers
are re-exported there, so callers keep one import. A run's start,
finish, and duration are judged as one set, and the schedule
advances by whole intervals past the finish so missed intervals
settle in one catch-up.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from frostline.errors import ValidationError
from frostline.jobs import MAX_DURATION_SECONDS, _moment
from frostline.timeutil import format_ts
from frostline.validation import require_int_range


def _advance(next_run: datetime, interval_minutes: int, finished: datetime) -> datetime:
    """First scheduled moment strictly after ``finished``.

    Whole intervals are added to the scheduled moment, so the
    cadence keeps its phase (a daily 02:00 job stays at 02:00)
    however late the run that settled it was.
    """
    interval = timedelta(minutes=interval_minutes)
    if finished < next_run:
        return next_run + interval
    steps = int((finished - next_run) / interval) + 1
    try:
        return next_run + steps * interval
    except OverflowError:
        raise ValidationError("the next run moment runs past the calendar") from None


def _shift(moment: datetime, seconds: int) -> datetime:
    try:
        return moment + timedelta(seconds=seconds)
    except OverflowError:
        raise ValidationError("the run window runs past the calendar") from None


def _run_window(
    *,
    started_at: str | None,
    finished_at: str | None,
    duration_seconds: int | None,
    at: datetime,
) -> tuple[datetime, datetime, int]:
    """Judge a run's start, finish, and duration as one set.

    Any two of the three determine the third; all three must agree.
    With none given the run is an instant at ``at``.
    """
    started = None if started_at is None else _moment(started_at, field="started_at")
    finished = None if finished_at is None else _moment(finished_at, field="finished_at")
    duration = None
    if duration_seconds is not None:
        duration = require_int_range(
            duration_seconds, field="duration_seconds", minimum=0, maximum=MAX_DURATION_SECONDS
        )
    if started is not None and finished is not None:
        span = int((finished - started).total_seconds())
        if span < 0:
            raise ValidationError(
                f"finished_at {format_ts(finished)} is before started_at {format_ts(started)}"
            )
        if duration is not None and duration != span:
            raise ValidationError(
                f"duration_seconds {duration} disagrees with started_at/finished_at "
                f"span of {span} seconds"
            )
        duration = span
    elif started is not None and duration is not None:
        finished = _shift(started, duration)
    elif finished is not None and duration is not None:
        started = _shift(finished, -duration)
    elif started is not None:
        finished, duration = started, 0
    elif finished is not None:
        started, duration = finished, 0
    elif duration is not None:
        finished = at
        started = _shift(finished, -duration)
    else:
        started = finished = at
        duration = 0
    if duration > MAX_DURATION_SECONDS:
        raise ValidationError(
            f"duration_seconds must be between 0 and {MAX_DURATION_SECONDS}, got {duration}"
        )
    return started, finished, duration
