"""Shared constants, row lookups, and helpers for permits to work.

The permit workflow (:mod:`frostline.permits`) and the reports
(:mod:`frostline.permits_reports`) name the same types and
statuses, select the same joined permit shape, and validate
timestamps the same way; those mechanics live here once.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.sites_common import active_site_id
from frostline.timeutil import clean_ts, moment_or_now, now_ts, parse_ts
from frostline.validation import add_filter, require_code

PERMIT_TYPES = (
    "hot_work",
    "confined_space",
    "electrical",
    "working_at_height",
    "cold_room_entry",
    "other",
)
PERMIT_STATUSES = ("draft", "issued", "active", "suspended", "closed", "cancelled")
# Statuses that hold the chamber against another permit and that
# the board and expiry alerts judge against the clock.
LIVE_STATUSES = ("issued", "active", "suspended")
RISK_LEVELS = ("low", "medium", "high")
ISOLATION_METHODS = ("lockout", "tagout", "valve_closed", "blanked", "other")

# A permit is a shift-scale authorisation, not a standing licence:
# two weeks is already generous, and anything longer should be
# re-assessed and re-issued rather than extended on paper.
MAX_VALIDITY_DAYS = 14

PERMIT_SELECT = (
    "SELECT p.*, s.code AS site_code, c.code AS chamber_code "
    "FROM permits p "
    "LEFT JOIN sites s ON s.id = p.site_id "
    "LEFT JOIN chambers c ON c.id = p.chamber_id "
)


# The shared timestamp guards, under the names this domain uses.
_clean_ts = clean_ts
_moment = moment_or_now


def _collapse_name(value: str) -> str:
    """Collapse internal spacing so ``Sam  Reed`` is ``Sam Reed``."""
    return " ".join(value.split())


def _permit_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="permit number")
    row: sqlite3.Row | None = conn.execute(
        PERMIT_SELECT + "WHERE p.number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("permit", normalized)
    return row


_audit = audit.entity_recorder("permit", "permits")


def _event(
    conn: sqlite3.Connection,
    permit_id: int,
    *,
    kind: str,
    at: str,
    actor_name: str = "",
    note: str = "",
) -> None:
    conn.execute(
        "INSERT INTO permit_events (permit_id, kind, at, actor_name, note) VALUES (?, ?, ?, ?, ?)",
        (permit_id, kind, at, actor_name, note),
    )


def _resolve_site_id(conn: sqlite3.Connection, site_code: str | None) -> int | None:
    return active_site_id(conn, site_code, refusal="permits cannot be issued there")


def _resolve_chamber(
    conn: sqlite3.Connection, chamber_code: str | None
) -> tuple[int | None, int | None]:
    """Resolve a chamber to ``(chamber_id, its site_id)``.

    A decommissioned chamber takes no new permits; a chamber in
    maintenance is exactly where permit work happens, so that
    status is welcome.
    """
    if chamber_code is None:
        return None, None
    normalized = require_code(chamber_code, field="chamber code")
    row = conn.execute(
        "SELECT id, status, site_id FROM chambers WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("chamber", normalized)
    if str(row["status"]) == "decommissioned":
        raise StateError(f"chamber {normalized} is decommissioned; permits cannot be issued there")
    site_id = row["site_id"]
    return int(row["id"]), int(site_id) if site_id is not None else None


def _validity_window(valid_from: str, valid_until: str) -> tuple[str, str]:
    start = _clean_ts(valid_from, field="valid from")
    until = _clean_ts(valid_until, field="valid until")
    if parse_ts(until) <= parse_ts(start):
        raise ValidationError(f"valid until {until} must be after valid from {start}")
    span_days = (parse_ts(until) - parse_ts(start)).total_seconds() / 86400
    if span_days > MAX_VALIDITY_DAYS:
        raise ValidationError(
            f"permit validity {start} to {until} is longer than {MAX_VALIDITY_DAYS} days; "
            "re-assess and re-issue instead of issuing a standing permit"
        )
    return start, until


def _check_chamber_conflict(
    conn: sqlite3.Connection,
    *,
    chamber_id: int | None,
    valid_from: str,
    valid_until: str,
    exclude_permit_id: int | None = None,
) -> None:
    """Refuse a live permit overlapping another in the same chamber.

    Windows are half-open: a permit starting exactly when another
    ends does not conflict. Drafts hold nothing -- the check runs
    when a permit is issued or extended, inside the write
    transaction, so two issuers racing the same chamber and window
    cannot both win.
    """
    if chamber_id is None:
        return
    placeholders = ", ".join("?" for _ in LIVE_STATUSES)
    row = conn.execute(
        f"SELECT number, permit_type, valid_from, valid_until FROM permits "  # noqa: S608
        f"WHERE chamber_id = ? AND status IN ({placeholders}) "
        "AND valid_from < ? AND ? < valid_until "
        "AND (? IS NULL OR id <> ?) ORDER BY valid_from, id LIMIT 1",
        (chamber_id, *LIVE_STATUSES, valid_until, valid_from, exclude_permit_id, exclude_permit_id),
    ).fetchone()
    if row is not None:
        raise ConflictError(
            f"permit {row['number']} ({row['permit_type']}) already covers this chamber "
            f"from {row['valid_from']} to {row['valid_until']}; "
            "overlapping permits in one chamber are refused"
        )


def _site_chamber_filter(
    clauses: list[str],
    params: list[object],
    site_code: str | None,
    chamber_code: str | None,
) -> None:
    """Optional site/chamber code filters for permit list queries."""
    add_filter(
        clauses,
        params,
        "s.code = ?",
        require_code(site_code, field="site code") if site_code is not None else None,
    )
    add_filter(
        clauses,
        params,
        "c.code = ?",
        require_code(chamber_code, field="chamber code") if chamber_code is not None else None,
    )


def _require_status(permit: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    if str(permit["status"]) not in allowed:
        raise StateError(
            f"permit {permit['number']} is {permit['status']}; {action} is not possible"
        )


def _transition(
    conn: sqlite3.Connection,
    permit: sqlite3.Row,
    *,
    to_status: str,
    assignments: str,
    params: tuple[Any, ...],
) -> None:
    """Guarded status update: the loser of a race gets a typed error."""
    cursor = conn.execute(
        f"UPDATE permits SET status = ?, {assignments}, updated_at = ? "  # noqa: S608
        "WHERE id = ? AND status = ?",
        (to_status, *params, now_ts(), permit["id"], permit["status"]),
    )
    if cursor.rowcount != 1:
        raise StateError(
            f"permit {permit['number']} changed under you (was {permit['status']}); "
            "reload and retry"
        )


from frostline.permits_records import _CHILD_TABLES as _CHILD_TABLES  # noqa: E402, PLC0414
from frostline.permits_records import _child_row as _child_row  # noqa: E402, PLC0414
from frostline.permits_records import _children as _children  # noqa: E402, PLC0414
from frostline.permits_records import _permit_dict as _permit_dict  # noqa: E402, PLC0414
from frostline.permits_records import _unrestored_points as _unrestored_points  # noqa: E402, PLC0414
