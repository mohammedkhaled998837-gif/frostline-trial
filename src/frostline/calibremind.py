"""Sensor calibration reminder rules, by sensor type.

A rule pins one sensor type to a calibration interval and a
warning window. Sensors carry no type of their own, so an
assignment records which type one sensor code is, and
:func:`due_list` joins the two against the sensor register:
the rule's due moment is the last calibration plus the
interval, the sensor's own recorded due moment counts too,
and whichever comes first bites. Never calibrated is due
now; retired sensors are left off; disabled rules remind
nobody. Stored rows are re-judged fail-closed; cleaning and
stored-row judgement live in :mod:`frostline.calibremind_common`.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline.calibremind_common import (
    MAX_INTERVAL_DAYS,
    MAX_NOTE,
    MAX_WARN_DAYS,
    _clean_interval,
    _clean_moment,
    _clean_note,
    _clean_warn,
    _present_assignment,
    _present_rule,
)
from frostline.calibremind_schema import require_calibremind_schema
from frostline.chambers_common import SENSOR_STATUSES
from frostline.db import fetch_all, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.holidays_common import _clean_bool
from frostline.schema_common import tables_present
from frostline.timeutil import format_ts, insert_stamped, normalize_ts, now_ts, parse_ts
from frostline.validation import require_code, require_pagination

_RULES = "SELECT * FROM calibration_reminder_rules"
_ASSIGNMENTS = "SELECT * FROM calibration_reminder_assignments"
_audit = audit.entity_recorder("calibration_reminder_rule", "calibration_reminder")

__all__ = [
    "MAX_INTERVAL_DAYS",
    "MAX_NOTE",
    "MAX_WARN_DAYS",
    "assign_sensor",
    "create_rule",
    "delete_rule",
    "due_list",
    "get_rule",
    "list_assignments",
    "list_rules",
    "unassign_sensor",
    "update_rule",
]


def _rule_row(conn: sqlite3.Connection, sensor_type: str) -> sqlite3.Row | None:
    rows = fetch_all(conn, f"{_RULES} WHERE sensor_type = ? COLLATE NOCASE", (sensor_type,))
    if len(rows) > 1:
        raise DatabaseError(f"calibration reminder rule {sensor_type} has duplicate identity rows")
    return rows[0] if rows else None


def _require_rule(conn: sqlite3.Connection, sensor_type: str) -> dict[str, Any]:
    row = _rule_row(conn, sensor_type)
    if row is None:
        raise NotFoundError("calibration reminder rule", sensor_type)
    return _present_rule(row)


def create_rule(
    conn: sqlite3.Connection,
    sensor_type: str,
    interval_days: int,
    *,
    warn_before_days: int = 30,
    note: str | None = None,
    enabled: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record the reminder rule for one sensor type."""
    require_calibremind_schema(conn)
    cleaned_type = require_code(sensor_type, field="sensor type")
    interval = _clean_interval(interval_days)
    warn = _clean_warn(warn_before_days, interval)
    cleaned_note = _clean_note(note)
    cleaned_enabled = _clean_bool(enabled, field="enabled")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        if _rule_row(conn, cleaned_type) is not None:
            raise ConflictError(
                f"sensor type {cleaned_type} already has a calibration reminder rule"
            )
        insert_stamped(
            conn,
            "calibration_reminder_rules",
            ("sensor_type", "interval_days", "warn_before_days", "note", "enabled"),
            (cleaned_type, interval, warn, cleaned_note, int(cleaned_enabled)),
            stamp=now_ts(),
            actor=cleaned_actor,
        )
        _audit(
            conn,
            cleaned_actor,
            "created",
            cleaned_type,
            {"interval_days": interval, "warn_before_days": warn, "enabled": cleaned_enabled},
        )
        return _require_rule(conn, cleaned_type)


def get_rule(conn: sqlite3.Connection, sensor_type: str) -> dict[str, Any]:
    require_calibremind_schema(conn)
    return _require_rule(conn, require_code(sensor_type, field="sensor type"))


def list_rules(
    conn: sqlite3.Connection,
    *,
    enabled: bool | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_calibremind_schema(conn)
    require_pagination(limit, offset)
    rows = fetch_all(conn, f"{_RULES} ORDER BY sensor_type")
    rules = [_present_rule(row) for row in rows]
    if enabled is not None:
        _clean_bool(enabled, field="enabled")
        rules = [rule for rule in rules if rule["enabled"] is enabled]
    return rules[offset : offset + limit]


def update_rule(
    conn: sqlite3.Connection,
    sensor_type: str,
    *,
    interval_days: int | None = None,
    warn_before_days: int | None = None,
    note: str | None = None,
    enabled: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Change a rule's interval, warning window, note, or state."""
    require_calibremind_schema(conn)
    cleaned_type = require_code(sensor_type, field="sensor type")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = _require_rule(conn, cleaned_type)
        interval = (
            current["interval_days"] if interval_days is None else _clean_interval(interval_days)
        )
        warn = (
            current["warn_before_days"]
            if warn_before_days is None
            else _clean_warn(warn_before_days, interval)
        )
        _clean_warn(warn, interval)
        cleaned_note = current["note"] if note is None else _clean_note(note)
        cleaned_enabled = (
            current["enabled"] if enabled is None else _clean_bool(enabled, field="enabled")
        )
        changed = [
            field
            for field, value in (
                ("interval_days", interval),
                ("warn_before_days", warn),
                ("note", cleaned_note),
                ("enabled", cleaned_enabled),
            )
            if current[field] != value
        ]
        if not changed:
            return {**current, "changed": []}
        conn.execute(
            "UPDATE calibration_reminder_rules SET interval_days = ?, warn_before_days = ?, "
            "note = ?, enabled = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (
                interval,
                warn,
                cleaned_note,
                int(cleaned_enabled),
                now_ts(),
                cleaned_actor,
                current["id"],
            ),
        )
        _audit(conn, cleaned_actor, "updated", cleaned_type, {"changed": changed})
        return {**_require_rule(conn, cleaned_type), "changed": changed}


def delete_rule(
    conn: sqlite3.Connection, sensor_type: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Delete a rule; assignments must be removed first."""
    require_calibremind_schema(conn)
    cleaned_type = require_code(sensor_type, field="sensor type")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = _require_rule(conn, cleaned_type)
        assigned = [
            _present_assignment(row)
            for row in fetch_all(
                conn, f"{_ASSIGNMENTS} WHERE sensor_type = ? COLLATE NOCASE", (cleaned_type,)
            )
        ]
        if assigned:
            raise ConflictError(
                f"sensor type {cleaned_type} still has {len(assigned)} assigned sensor(s); "
                "unassign them before deleting the rule"
            )
        conn.execute("DELETE FROM calibration_reminder_rules WHERE id = ?", (current["id"],))
        _audit(conn, cleaned_actor, "deleted", cleaned_type, {})
        return {**current, "deleted": True}


def _require_sensor(conn: sqlite3.Connection, sensor_code: str) -> sqlite3.Row | None:
    """The register row for a sensor, when the register exists."""
    if not tables_present(conn, ("sensors",)):
        return None
    rows = fetch_all(conn, "SELECT * FROM sensors WHERE code = ? COLLATE NOCASE", (sensor_code,))
    if not rows:
        raise NotFoundError("sensor", sensor_code)
    if len(rows) > 1:
        raise DatabaseError(f"sensor {sensor_code} is incoherent: duplicate identity rows")
    return rows[0]


def assign_sensor(
    conn: sqlite3.Connection,
    sensor_code: str,
    sensor_type: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Say which type one sensor is; reassigning moves it."""
    require_calibremind_schema(conn)
    cleaned_code = require_code(sensor_code, field="sensor code")
    cleaned_type = require_code(sensor_type, field="sensor type")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        _require_rule(conn, cleaned_type)
        _require_sensor(conn, cleaned_code)
        rows = fetch_all(
            conn, f"{_ASSIGNMENTS} WHERE sensor_code = ? COLLATE NOCASE", (cleaned_code,)
        )
        if len(rows) > 1:
            raise DatabaseError(
                f"calibration reminder assignment {cleaned_code} has duplicate identity rows"
            )
        stamp = now_ts()
        if rows:
            current = _present_assignment(rows[0])
            if current["sensor_type"] == cleaned_type:
                return {**current, "changed": []}
            conn.execute(
                "UPDATE calibration_reminder_assignments SET sensor_type = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?",
                (cleaned_type, stamp, cleaned_actor, current["id"]),
            )
            _audit(
                conn,
                cleaned_actor,
                "reassigned",
                cleaned_code,
                {"from": current["sensor_type"], "to": cleaned_type},
            )
            changed = ["sensor_type"]
        else:
            conn.execute(
                "INSERT INTO calibration_reminder_assignments (sensor_code, sensor_type, "
                "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?)",
                (cleaned_code, cleaned_type, stamp, cleaned_actor, stamp, cleaned_actor),
            )
            _audit(conn, cleaned_actor, "assigned", cleaned_code, {"sensor_type": cleaned_type})
            changed = ["sensor_type"]
        row = fetch_all(conn, f"{_ASSIGNMENTS} WHERE sensor_code = ?", (cleaned_code,))[0]
        return {**_present_assignment(row), "changed": changed}


def unassign_sensor(
    conn: sqlite3.Connection, sensor_code: str, *, actor: str | None = None
) -> dict[str, Any]:
    require_calibremind_schema(conn)
    cleaned_code = require_code(sensor_code, field="sensor code")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        rows = fetch_all(
            conn, f"{_ASSIGNMENTS} WHERE sensor_code = ? COLLATE NOCASE", (cleaned_code,)
        )
        if not rows:
            raise NotFoundError("calibration reminder assignment", cleaned_code)
        if len(rows) > 1:
            raise DatabaseError(
                f"calibration reminder assignment {cleaned_code} has duplicate identity rows"
            )
        current = _present_assignment(rows[0])
        conn.execute("DELETE FROM calibration_reminder_assignments WHERE id = ?", (current["id"],))
        _audit(
            conn, cleaned_actor, "unassigned", cleaned_code, {"sensor_type": current["sensor_type"]}
        )
        return {**current, "deleted": True}


def _judge_assignment_links(conn: sqlite3.Connection, assignments: list[dict[str, Any]]) -> None:
    """Every assignment must name a real rule and, once the sensor
    register exists, a real sensor; an orphan is incoherent here
    just as it is at assignment time. Unassign stays the repair.
    """
    rule_types = {row["sensor_type"] for row in fetch_all(conn, _RULES)}
    for assignment in assignments:
        if assignment["sensor_type"] not in rule_types:
            raise DatabaseError(
                f"calibration reminder assignment {assignment['sensor_code']} names "
                f"missing rule {assignment['sensor_type']}"
            )
        try:
            _require_sensor(conn, assignment["sensor_code"])
        except NotFoundError:
            raise DatabaseError(
                f"calibration reminder assignment {assignment['sensor_code']} names "
                "a sensor the register does not hold"
            ) from None


def list_assignments(
    conn: sqlite3.Connection,
    *,
    sensor_type: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_calibremind_schema(conn)
    require_pagination(limit, offset)
    rows = fetch_all(conn, f"{_ASSIGNMENTS} ORDER BY sensor_type, sensor_code")
    assignments = [_present_assignment(row) for row in rows]
    _judge_assignment_links(conn, assignments)
    if sensor_type is not None:
        cleaned = require_code(sensor_type, field="sensor type")
        assignments = [a for a in assignments if a["sensor_type"] == cleaned]
    return assignments[offset : offset + limit]


def _judge_due_sensor(sensor: sqlite3.Row | None, sensor_code: str) -> tuple[str, str, str] | None:
    """Judge a register row for the due list, fail-closed.

    Returns ``(status, last_calibrated_at, calibration_due_at)``,
    or ``None`` for a retired sensor. Without a register the
    sensor is simply unknown: never calibrated, due now.
    """
    if sensor is None:
        return ("", "", "")
    if sensor["code"] != sensor_code:
        raise DatabaseError(f"sensor {sensor_code} is incoherent: stored code is not canonical")
    if sensor["status"] not in SENSOR_STATUSES:
        raise DatabaseError(
            f"sensor {sensor_code} is incoherent: "
            f"status {sensor['status']!r} is not a sensor status"
        )
    if sensor["status"] == "retired":
        return None
    stamps: dict[str, str] = {}
    for field in ("last_calibrated_at", "calibration_due_at"):
        value = sensor[field]
        if not isinstance(value, str):
            raise DatabaseError(f"sensor {sensor_code} is incoherent: {field} is not text")
        try:
            canonical = not value or normalize_ts(value, field=field) == value
        except (ValidationError, OverflowError):
            canonical = False
        if not canonical:
            raise DatabaseError(f"sensor {sensor_code} is incoherent: {field} is not canonical")
        stamps[field] = value
    last = stamps["last_calibrated_at"]
    own_due = stamps["calibration_due_at"]
    if last and own_due and own_due <= last:
        raise DatabaseError(
            f"sensor {sensor_code} is incoherent: calibration due is not after the last calibration"
        )
    return (str(sensor["status"]), last, own_due)


def due_list(
    conn: sqlite3.Connection,
    *,
    at: str | None = None,
    horizon_days: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Assigned sensors due or inside their warning window, urgent first.

    ``horizon_days`` replaces each rule's warning window when given.
    """
    require_calibremind_schema(conn)
    require_pagination(limit, 0)
    if horizon_days is not None and (
        type(horizon_days) is not int or not 0 <= horizon_days <= 3650
    ):
        raise ValidationError(f"horizon must be 0-3650 days, got {horizon_days!r}")
    moment = _clean_moment(at)
    rules = {rule["sensor_type"]: rule for rule in list_rules(conn, limit=10_000)}
    entries: list[dict[str, Any]] = []
    for assignment in list_assignments(conn, limit=10_000):
        rule = rules.get(assignment["sensor_type"])
        if rule is None:
            raise DatabaseError(
                f"calibration reminder assignment {assignment['sensor_code']} names "
                f"missing rule {assignment['sensor_type']}"
            )
        if not rule["enabled"]:
            continue
        sensor = _require_sensor(conn, assignment["sensor_code"])
        judged = _judge_due_sensor(sensor, assignment["sensor_code"])
        if judged is None:  # retired sensors are left off
            continue
        status, last, own_due = judged
        rule_due = None
        if last:
            try:
                rule_due = parse_ts(last, field="last calibrated at") + timedelta(
                    days=rule["interval_days"]
                )
            except OverflowError:
                raise ValidationError(
                    f"sensor {assignment['sensor_code']} rule due moment falls "
                    "outside the representable calendar"
                ) from None
        candidates = [
            d for d in (rule_due, parse_ts(own_due, field="due") if own_due else None) if d
        ]
        effective = min(candidates) if candidates else None
        warn = rule["warn_before_days"] if horizon_days is None else horizon_days
        if effective is not None:
            try:
                deadline = moment + timedelta(days=warn)
            except OverflowError:
                raise ValidationError(
                    "warning horizon falls outside the representable calendar"
                ) from None
            if effective > deadline:
                continue
        entries.append(
            {
                "sensor_code": assignment["sensor_code"],
                "sensor_type": assignment["sensor_type"],
                "status": status,
                "interval_days": rule["interval_days"],
                "warn_before_days": rule["warn_before_days"],
                "last_calibrated_at": last,
                "rule_due_at": format_ts(rule_due) if rule_due else "",
                "sensor_due_at": own_due,
                "due_at": format_ts(effective) if effective else "",
                "never_calibrated": not last,
                "overdue": effective is None or effective <= moment,
                "days_until_due": (effective.date() - moment.date()).days if effective else None,
            }
        )
    # Urgent first by the due moment itself, not the calendar day:
    # a sensor overdue this morning outranks one due tonight, so a
    # short page still surfaces the overdue row. No due moment
    # (never calibrated, nothing recorded) sorts first of all.
    entries.sort(key=lambda e: (bool(e["due_at"]), e["due_at"], e["sensor_code"]))
    return entries[:limit]
