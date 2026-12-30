"""Permit child rows: hazards, controls, and isolation points.

Split from :mod:`frostline.permits` at the child-row seam and
re-exported there. Hazards and controls are assessed while the
permit is a draft; isolation points may be named and applied up
to acceptance, and restored only when the permit is not active.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.permits_common import (
    ISOLATION_METHODS,
    RISK_LEVELS,
    _audit,
    _child_row,
    _moment,
    _permit_dict,
    _permit_row,
    _require_status,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text, require_choice, require_text


def add_hazard(
    conn: sqlite3.Connection,
    number: str,
    *,
    description: str,
    risk_level: str = "medium",
    actor: str | None = None,
) -> Record:
    """Name one hazard on a draft permit."""
    require_permits_schema(conn)
    clean = require_text(description, field="hazard description", max_length=500)
    clean_risk = require_choice(risk_level, RISK_LEVELS, field="risk level")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft",), "adding hazards")
        conn.execute(
            "INSERT INTO permit_hazards (permit_id, description, risk_level, created_at) "
            "VALUES (?, ?, ?, ?)",
            (permit["id"], clean, clean_risk, now_ts()),
        )
        _audit(conn, actor, "hazard.add", permit["number"], {"risk_level": clean_risk})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def add_control(
    conn: sqlite3.Connection,
    number: str,
    *,
    description: str,
    actor: str | None = None,
) -> Record:
    """Add one control-checklist item to a draft permit."""
    require_permits_schema(conn)
    clean = require_text(description, field="control description", max_length=500)
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft",), "adding controls")
        conn.execute(
            "INSERT INTO permit_controls (permit_id, description, created_at) VALUES (?, ?, ?)",
            (permit["id"], clean, now_ts()),
        )
        _audit(conn, actor, "control.add", permit["number"], {})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def confirm_control(
    conn: sqlite3.Connection,
    number: str,
    control_id: int,
    *,
    confirmed_by: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Confirm one control is in place; the first confirmation stands."""
    require_permits_schema(conn)
    clean_by = require_text(confirmed_by, field="confirmed by", max_length=80)
    confirmed_at = _moment(at, field="confirmed at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft", "issued"), "confirming controls")
        control = _child_row(conn, "control", permit, control_id)
        if str(control["confirmed_at"]):
            return _permit_dict(conn, permit, children=True)
        conn.execute(
            "UPDATE permit_controls SET confirmed_at = ?, confirmed_by = ? WHERE id = ?",
            (confirmed_at, clean_by, control["id"]),
        )
        _audit(
            conn,
            actor,
            "control.confirm",
            permit["number"],
            {"control_id": int(control["id"]), "confirmed_by": clean_by},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def add_isolation(
    conn: sqlite3.Connection,
    number: str,
    *,
    point: str,
    method: str = "lockout",
    lock_reference: str = "",
    actor: str | None = None,
) -> Record:
    """Name one isolation point on a draft or issued permit."""
    require_permits_schema(conn)
    clean_point = require_text(point, field="isolation point", max_length=300)
    clean_method = require_choice(method, ISOLATION_METHODS, field="isolation method")
    clean_lock = optional_text(lock_reference, field="lock reference", max_length=80)
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft", "issued"), "adding isolation points")
        conn.execute(
            "INSERT INTO permit_isolations (permit_id, point, method, lock_reference, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (permit["id"], clean_point, clean_method, clean_lock, now_ts()),
        )
        _audit(conn, actor, "isolation.add", permit["number"], {"method": clean_method})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def apply_isolation(
    conn: sqlite3.Connection,
    number: str,
    isolation_id: int,
    *,
    isolated_by: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record an isolation point made safe (lock applied, valve shut)."""
    require_permits_schema(conn)
    clean_by = require_text(isolated_by, field="isolated by", max_length=80)
    isolated_at = _moment(at, field="isolated at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft", "issued", "suspended"), "applying isolations")
        point = _child_row(conn, "isolation", permit, isolation_id)
        if str(point["isolated_at"]) and not str(point["restored_at"]):
            return _permit_dict(conn, permit, children=True)
        if str(point["restored_at"]) and parse_ts(isolated_at) < parse_ts(
            str(point["restored_at"])
        ):
            raise ValidationError(
                f"isolated at {isolated_at} is before restored at {point['restored_at']}"
            )
        conn.execute(
            "UPDATE permit_isolations SET isolated_at = ?, isolated_by = ?, "
            "restored_at = '', restored_by = '' WHERE id = ?",
            (isolated_at, clean_by, point["id"]),
        )
        _audit(
            conn,
            actor,
            "isolation.apply",
            permit["number"],
            {"isolation_id": int(point["id"]), "isolated_by": clean_by},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def restore_isolation(
    conn: sqlite3.Connection,
    number: str,
    isolation_id: int,
    *,
    restored_by: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record an isolation point restored to service.

    Refused while the permit is active: restoring energy under a
    live permit is exactly what the permit exists to prevent.
    Suspend first, or restore as part of the closing handback.
    """
    require_permits_schema(conn)
    clean_by = require_text(restored_by, field="restored by", max_length=80)
    restored_at = _moment(at, field="restored at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft", "issued", "suspended"), "restoring isolations")
        point = _child_row(conn, "isolation", permit, isolation_id)
        if not str(point["isolated_at"]):
            raise StateError(f"isolation point {point['point']!r} was never applied")
        if str(point["restored_at"]):
            return _permit_dict(conn, permit, children=True)
        if parse_ts(restored_at) < parse_ts(str(point["isolated_at"])):
            raise ValidationError(
                f"restored at {restored_at} is before isolated at {point['isolated_at']}"
            )
        conn.execute(
            "UPDATE permit_isolations SET restored_at = ?, restored_by = ? WHERE id = ?",
            (restored_at, clean_by, point["id"]),
        )
        _audit(
            conn,
            actor,
            "isolation.restore",
            permit["number"],
            {"isolation_id": int(point["id"]), "restored_by": clean_by},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)
