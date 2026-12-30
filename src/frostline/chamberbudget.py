"""Monthly energy budgets per chamber, with a variance report.

A budget pins one chamber to one calendar month and a ceiling
in exact integer milli-kWh. :func:`variance_report` joins the
month's budgets against the chamber meters' consumption (the
same dial segments the energy reports price, resets included),
so a month reads as within, tight (past its alert share), or
over its ceiling. A chamber with no meter, or a database with
no energy tables yet, reports as unmetered rather than zero:
no reading is not no consumption. Disabled budgets are parked
history and stay off the report. Stored rows are re-judged
fail-closed; a hand-restored row that is not exactly what the
service would have written is incoherent, never presented
leniently.
"""

from __future__ import annotations

import sqlite3
from calendar import monthrange
from datetime import date
from typing import Any

from frostline import audit
from frostline.chamberbudget_common import (
    MAX_ALERT_PERCENT,
    MAX_BUDGET_MILLI_KWH,
    MAX_NOTE,
    _clean_alert,
    _clean_budget,
    _clean_month,
    _clean_note,
    _present,
)
from frostline.chamberbudget_schema import require_chamberbudget_schema
from frostline.chambers_common import CHAMBER_STATUSES
from frostline.db import fetch_all, transaction
from frostline.energy import consumption_between, format_kwh, meter_readings
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidaypack_common import clean_actor
from frostline.holidays_common import _clean_bool
from frostline.schema_common import tables_present
from frostline.timeutil import insert_stamped, normalize_ts, now_ts
from frostline.validation import require_code, require_pagination

_SELECT = "SELECT * FROM chamber_energy_budgets"
_audit = audit.entity_recorder("chamber_energy_budget", "chamber_budget")

__all__ = [
    "MAX_ALERT_PERCENT",
    "MAX_BUDGET_MILLI_KWH",
    "MAX_NOTE",
    "create_budget",
    "delete_budget",
    "get_budget",
    "list_budgets",
    "update_budget",
    "variance_report",
]


def _require_chamber(conn: sqlite3.Connection, chamber_code: str, *, for_write: bool) -> int | None:
    """Judge the chamber against the register when it exists.

    Returns the chamber id, or ``None`` without a register. A
    decommissioned chamber keeps its recorded budgets readable
    and deletable but takes no new or changed ceiling.
    """
    if not tables_present(conn, ("chambers",)):
        return None
    rows = fetch_all(
        conn, "SELECT id, code, status FROM chambers WHERE code = ? COLLATE NOCASE", (chamber_code,)
    )
    if not rows:
        raise NotFoundError("chamber", chamber_code)
    if len(rows) > 1:
        raise DatabaseError(f"chamber {chamber_code} is incoherent: duplicate identity rows")
    if rows[0]["code"] != chamber_code:
        raise DatabaseError(f"chamber {chamber_code} is incoherent: stored code is not canonical")
    if rows[0]["status"] not in CHAMBER_STATUSES:
        raise DatabaseError(
            f"chamber {chamber_code} is incoherent: unknown status {rows[0]['status']!r}"
        )
    if for_write and rows[0]["status"] == "decommissioned":
        raise StateError(f"chamber {chamber_code} is decommissioned and takes no energy budgets")
    return int(rows[0]["id"])


def _budget_row(
    conn: sqlite3.Connection, chamber_code: str, period_month: str
) -> sqlite3.Row | None:
    rows = fetch_all(
        conn,
        f"{_SELECT} WHERE chamber_code = ? COLLATE NOCASE AND period_month = ?",
        (chamber_code, period_month),
    )
    if len(rows) > 1:
        raise DatabaseError(
            f"chamber energy budget {chamber_code}/{period_month} has duplicate identity rows"
        )
    return rows[0] if rows else None


def _require_budget(
    conn: sqlite3.Connection, chamber_code: str, period_month: str
) -> dict[str, Any]:
    row = _budget_row(conn, chamber_code, period_month)
    if row is None:
        raise NotFoundError("chamber energy budget", f"{chamber_code}/{period_month}")
    return _present(row)


def create_budget(
    conn: sqlite3.Connection,
    chamber_code: str,
    period_month: str,
    budget_milli_kwh: int,
    *,
    alert_percent: int = 90,
    note: str | None = None,
    enabled: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record one chamber's energy ceiling for one month."""
    require_chamberbudget_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    cleaned_month = _clean_month(period_month)
    budget = _clean_budget(budget_milli_kwh)
    alert = _clean_alert(alert_percent)
    cleaned_note = _clean_note(note)
    cleaned_enabled = _clean_bool(enabled, field="enabled")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        _require_chamber(conn, cleaned_chamber, for_write=True)
        if _budget_row(conn, cleaned_chamber, cleaned_month) is not None:
            raise ConflictError(
                f"chamber {cleaned_chamber} already has an energy budget for {cleaned_month}"
            )
        insert_stamped(
            conn,
            "chamber_energy_budgets",
            (
                "chamber_code",
                "period_month",
                "budget_milli_kwh",
                "alert_percent",
                "note",
                "enabled",
            ),
            (cleaned_chamber, cleaned_month, budget, alert, cleaned_note, int(cleaned_enabled)),
            stamp=now_ts(),
            actor=cleaned_actor,
        )
        _audit(
            conn,
            cleaned_actor,
            "created",
            f"{cleaned_chamber}/{cleaned_month}",
            {"budget_milli_kwh": budget, "alert_percent": alert, "enabled": cleaned_enabled},
        )
        return _require_budget(conn, cleaned_chamber, cleaned_month)


def get_budget(conn: sqlite3.Connection, chamber_code: str, period_month: str) -> dict[str, Any]:
    require_chamberbudget_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    cleaned_month = _clean_month(period_month)
    budget = _require_budget(conn, cleaned_chamber, cleaned_month)
    _require_chamber(conn, cleaned_chamber, for_write=False)
    return budget


def list_budgets(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    period_month: str | None = None,
    enabled: bool | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_chamberbudget_schema(conn)
    require_pagination(limit, offset)
    # The caller's filters are judged before any stored row, so a
    # bad filter is never masked by a corrupt budget elsewhere.
    cleaned_chamber = (
        None if chamber_code is None else require_code(chamber_code, field="chamber code")
    )
    cleaned_month = None if period_month is None else _clean_month(period_month)
    if enabled is not None:
        _clean_bool(enabled, field="enabled")
    rows = fetch_all(conn, f"{_SELECT} ORDER BY period_month, chamber_code")
    budgets = [_present(row) for row in rows]
    for budget in budgets:
        _require_chamber(conn, budget["chamber_code"], for_write=False)
    if cleaned_chamber is not None:
        budgets = [b for b in budgets if b["chamber_code"] == cleaned_chamber]
    if cleaned_month is not None:
        budgets = [b for b in budgets if b["period_month"] == cleaned_month]
    if enabled is not None:
        budgets = [b for b in budgets if b["enabled"] is enabled]
    return budgets[offset : offset + limit]


def update_budget(
    conn: sqlite3.Connection,
    chamber_code: str,
    period_month: str,
    *,
    budget_milli_kwh: int | None = None,
    alert_percent: int | None = None,
    note: str | None = None,
    enabled: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Change a budget's ceiling, alert share, note, or state."""
    require_chamberbudget_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    cleaned_month = _clean_month(period_month)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = _require_budget(conn, cleaned_chamber, cleaned_month)
        budget = (
            current["budget_milli_kwh"]
            if budget_milli_kwh is None
            else _clean_budget(budget_milli_kwh)
        )
        alert = current["alert_percent"] if alert_percent is None else _clean_alert(alert_percent)
        cleaned_note = current["note"] if note is None else _clean_note(note)
        cleaned_enabled = (
            current["enabled"] if enabled is None else _clean_bool(enabled, field="enabled")
        )
        changed = [
            field
            for field, value in (
                ("budget_milli_kwh", budget),
                ("alert_percent", alert),
                ("note", cleaned_note),
                ("enabled", cleaned_enabled),
            )
            if current[field] != value
        ]
        if not changed:
            # A no-op still presents the budget, so an orphan is
            # judged exactly as get judges it; a decommissioned
            # chamber's recorded budget stays readable history.
            _require_chamber(conn, cleaned_chamber, for_write=False)
            return {**current, "changed": []}
        # Rewording or parking a decommissioned chamber's budget is
        # history-keeping; a new ceiling or a re-enabled budget is not.
        ceiling_change = any(
            field in changed for field in ("budget_milli_kwh", "alert_percent")
        ) or (cleaned_enabled and not current["enabled"])
        _require_chamber(conn, cleaned_chamber, for_write=ceiling_change)
        conn.execute(
            "UPDATE chamber_energy_budgets SET budget_milli_kwh = ?, alert_percent = ?, "
            "note = ?, enabled = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (
                budget,
                alert,
                cleaned_note,
                int(cleaned_enabled),
                now_ts(),
                cleaned_actor,
                current["id"],
            ),
        )
        _audit(
            conn,
            cleaned_actor,
            "updated",
            f"{cleaned_chamber}/{cleaned_month}",
            {"changed": changed},
        )
        return {**_require_budget(conn, cleaned_chamber, cleaned_month), "changed": changed}


def delete_budget(
    conn: sqlite3.Connection, chamber_code: str, period_month: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Delete a budget outright; the repair path for an orphan."""
    require_chamberbudget_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    cleaned_month = _clean_month(period_month)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = _require_budget(conn, cleaned_chamber, cleaned_month)
        conn.execute("DELETE FROM chamber_energy_budgets WHERE id = ?", (current["id"],))
        _audit(conn, cleaned_actor, "deleted", f"{cleaned_chamber}/{cleaned_month}", {})
        return {**current, "deleted": True}


def _month_bounds(period_month: str) -> tuple[date, date]:
    year, month = int(period_month[:4]), int(period_month[5:7])
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _judge_readings(rows: list[sqlite3.Row], meter_id: int) -> None:
    """Stored readings are re-judged before the report prices them.

    A hand-restored dial value, stamp, or kind that is not exactly
    what the energy service would have written is incoherent,
    never ordered by string or crashed on raw.
    """
    for row in rows:
        try:
            canonical = (
                isinstance(row["read_at"], str)
                and normalize_ts(row["read_at"], field="read at") == row["read_at"]
                and type(row["cumulative_milli_kwh"]) is int
                and row["cumulative_milli_kwh"] >= 0
                and row["reading_kind"] in ("normal", "reset", "replacement")
            )
        except (ValidationError, OverflowError):
            canonical = False
        if not canonical:
            raise DatabaseError(f"energy meter {meter_id} reading row {row['id']} is incoherent")


def _actual_milli_kwh(
    conn: sqlite3.Connection, chamber_id: int | None, start: date, end: date
) -> tuple[int | None, int, bool]:
    """Metered consumption for one chamber over the month.

    Returns ``(actual, meter_count, complete)``; actual is
    ``None`` when nothing meters the chamber, including a meter
    with no reading that says anything about the month: no
    reading is not no consumption.
    """
    if chamber_id is None or not tables_present(conn, ("energy_meters", "energy_meter_readings")):
        return None, 0, False
    meters = fetch_all(conn, "SELECT id FROM energy_meters WHERE chamber_id = ?", (chamber_id,))
    if not meters:
        return None, 0, False
    actual = 0
    readings_used = 0
    complete = True
    for meter in meters:
        readings = meter_readings(conn, int(meter["id"]))
        _judge_readings(readings, int(meter["id"]))
        try:
            result = consumption_between(readings, start, end)
        except OverflowError:
            raise ValidationError(
                "variance month falls outside the representable calendar"
            ) from None
        actual += int(result["consumption_milli_kwh"])
        readings_used += int(result["readings_used"])
        complete = complete and bool(result["complete"])
    if readings_used == 0:
        return None, len(meters), False
    return actual, len(meters), complete


def variance_report(
    conn: sqlite3.Connection,
    period_month: str,
    *,
    chamber_code: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Enabled budgets for one month against metered consumption.

    Worst first: over the ceiling, then tight (past the alert
    share), then within, then unmetered; inside a band the
    fullest month leads. ``percent_used_bp`` is exact basis
    points of the ceiling (10000 = 100%), floored.
    """
    require_chamberbudget_schema(conn)
    require_pagination(limit, 0)
    cleaned_month = _clean_month(period_month)
    cleaned_chamber = (
        None if chamber_code is None else require_code(chamber_code, field="chamber code")
    )
    start, end = _month_bounds(cleaned_month)
    budgets = [
        budget
        for budget in list_budgets(conn, period_month=cleaned_month, enabled=True, limit=10_000)
        if cleaned_chamber is None or budget["chamber_code"] == cleaned_chamber
    ]
    entries: list[dict[str, Any]] = []
    for budget in budgets:
        chamber_id = _require_chamber(conn, budget["chamber_code"], for_write=False)
        actual, meter_count, complete = _actual_milli_kwh(conn, chamber_id, start, end)
        ceiling = int(budget["budget_milli_kwh"])
        if actual is None:
            status, percent_bp, variance = "unmetered", None, None
        else:
            percent_bp = actual * 10_000 // ceiling
            variance = ceiling - actual
            if actual > ceiling:
                status = "over"
            elif percent_bp >= int(budget["alert_percent"]) * 100:
                status = "tight"
            else:
                status = "within"
        entries.append(
            {
                "chamber_code": budget["chamber_code"],
                "period_month": cleaned_month,
                "budget_milli_kwh": ceiling,
                "budget_kwh": budget["budget_kwh"],
                "alert_percent": budget["alert_percent"],
                "actual_milli_kwh": actual,
                "actual_kwh": format_kwh(actual) if actual is not None else None,
                "variance_milli_kwh": variance,
                "variance_kwh": format_kwh(variance) if variance is not None else None,
                "percent_used_bp": percent_bp,
                "status": status,
                "meter_count": meter_count,
                "complete": complete,
            }
        )
    rank = {"over": 0, "tight": 1, "within": 2, "unmetered": 3}
    entries.sort(key=lambda e: (rank[e["status"]], -(e["percent_used_bp"] or 0), e["chamber_code"]))
    return entries[:limit]
