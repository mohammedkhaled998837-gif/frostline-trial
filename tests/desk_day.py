"""The suite's desk day: one fixed start, then time runs normally.

The tests seed fictional records around December 2026 (an expiry of
2027-06-30, a contract ending 2026-12-31), so what "today" means
inside a test must not depend on the calendar day the suite happens
to run on. Every test starts at noon on 2026-12-31 UTC, so a record
stamped earlier that same day is never in the future, and the clock
then ticks at its normal speed from there.

``install`` points the program's one time source,
``frostline.timeutil.utcnow``, at this clock. Everything else in the
program reads the time through that function (``now_ts`` and
``today_utc`` call it), so no program code changes. Tests that need
the current moment themselves take it from here too (``now`` /
``today``), never from ``datetime.now`` or ``date.today``.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timezone

from frostline import timeutil

UTC = timezone.utc

DESK_DAY = date(2026, 12, 31)
START = datetime(2026, 12, 31, 12, tzinfo=UTC)

_state = {"offset": START - datetime.now(UTC)}


def now() -> datetime:
    """The desk clock: the fixed start plus real elapsed time."""
    return datetime.now(UTC) + _state["offset"]


def today() -> date:
    return now().date()


def reset() -> None:
    """Restart the desk clock at noon on the desk day."""
    _state["offset"] = START - datetime.now(UTC)


def install() -> None:
    """Point ``frostline.timeutil.utcnow`` at the desk clock.

    Modules that imported ``utcnow`` by name before this ran still
    hold the original function, so those references are rebound too.
    Modules imported afterwards pick the desk clock up from
    ``timeutil`` itself.
    """
    original = timeutil.utcnow
    if original is now:
        return
    timeutil.utcnow = now
    for module in list(sys.modules.values()):
        if module is None or not getattr(module, "__name__", "").startswith("frostline"):
            continue
        if getattr(module, "utcnow", None) is original:
            module.utcnow = now  # type: ignore[attr-defined]
