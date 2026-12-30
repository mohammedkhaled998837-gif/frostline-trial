"""Tempering and blast-freeze jobs: scheduling and lifecycle.

A job moves one customer's lots through a chamber to a target core
temperature: ``blast_freeze`` drives core temperature to (or below)
the target in a blast cell, ``temper`` conditions product to a target
within a tolerance band in a chiller or ambient room. Jobs run
``scheduled -> running -> completed/failed``, or ``scheduled ->
cancelled``; a running job must complete or fail so the product
outcome is always recorded. Chamber suitability is by kind and
capability (the band must reach or contain the target), and
concurrent running jobs per chamber are capped by a limit in
``tempering_chamber_limits`` (default one load at a time).

Units are committed at scheduling and cannot be promised twice;
stock shipped out from under a scheduled job blocks its start.
Recording completion with an achieved temperature that misses the
target fails the job and holds its lots (quarantined through the
inventory transition when allowed). The charge is exact integer
arithmetic: units x rate cents per unit-hour x started hours.
Presentation, constants, and reports: :mod:`frostline.tempering_reports`.
Scheduling: :mod:`frostline.tempering_scheduling`, re-exported below.
Job lifecycle (start/complete/fail/cancel):
:mod:`frostline.tempering_lifecycle`, re-exported below.
"""

from __future__ import annotations

import sqlite3

from frostline import audit


# Full-action form stays for the lifecycle module; scheduling uses the suffix form.
def _audit(
    conn: sqlite3.Connection, actor: str | None, action: str, number: str, detail: Record
) -> None:
    audit.record(conn, actor, action, "tempering_job", number, detail)


# Scheduling names live in tempering_scheduling; re-exported here so
# existing ``frostline.tempering`` imports (including the lifecycle
# module's shared helpers) keep working. Imported before the
# lifecycle names because that module uses these helpers.
from frostline.tempering_scheduling import (  # noqa: E402, I001
    MAX_PLANNED_MINUTES,  # noqa: F401
    MAX_TOLERANCE_MILLI,  # noqa: F401
    Record,
    _audit_job,  # noqa: F401
    _check_chamber_suits,  # noqa: F401
    _lot_position,  # noqa: F401
    _next_job_number,  # noqa: F401
    _require_int,  # noqa: F401
    _result,  # noqa: F401
    schedule_job,
)

# Lifecycle names live in tempering_lifecycle; re-exported here so
# existing ``frostline.tempering`` imports keep working. Imported at
# the bottom because that module uses this module's shared helpers.
from frostline.tempering_lifecycle import (  # noqa: E402
    cancel_job,
    complete_job,
    fail_job,
    start_job,
)

__all__ = ["cancel_job", "complete_job", "fail_job", "schedule_job", "start_job"]
