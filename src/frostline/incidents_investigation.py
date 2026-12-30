"""Incident investigation record (split from incidents)."""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.incidents import get_incident
from frostline.incidents_common import (
    _audit,
    add_timeline,
    guarded_incident_update,
    incident_row,
    require_not_terminal,
    status_timeline,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_text


def start_investigation(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> Record:
    require_incidents_schema(conn)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) != "open":
            raise StateError(
                f"incident {row['number']} is {row['status']}; it cannot start investigation"
            )
        guarded_incident_update(
            conn,
            row,
            "UPDATE incidents SET status = 'investigating', updated_at = ? "
            "WHERE id = ? AND status = 'open'",
            (now_ts(), row["id"]),
        )
        status_timeline(conn, row, "Investigation started.", actor)
        _audit(conn, actor, "investigate", str(row["number"]), {})
    return get_incident(conn, number)


def record_containment(
    conn: sqlite3.Connection,
    number: str,
    *,
    containment: str,
    actor: str | None = None,
) -> Record:
    """Record (or replace) the immediate containment measure."""
    require_incidents_schema(conn)
    clean = require_text(containment, field="containment", max_length=2000)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) not in ("open", "investigating"):
            raise StateError(
                f"incident {row['number']} is {row['status']}; its containment is settled"
            )
        conn.execute(
            "UPDATE incidents SET containment = ?, updated_at = ? WHERE id = ?",
            (clean, now_ts(), row["id"]),
        )
        add_timeline(conn, int(row["id"]), kind="containment", body=clean, author=actor)
        _audit(conn, actor, "containment", str(row["number"]), {})
    return get_incident(conn, number)


def record_root_cause(
    conn: sqlite3.Connection,
    number: str,
    *,
    root_cause: str,
    actor: str | None = None,
) -> Record:
    """Record the root cause; an open incident starts investigating."""
    require_incidents_schema(conn)
    clean = require_text(root_cause, field="root cause", max_length=2000)
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if str(row["status"]) not in ("open", "investigating"):
            raise StateError(
                f"incident {row['number']} is {row['status']}; its root cause is already settled"
            )
        conn.execute(
            "UPDATE incidents SET root_cause = ?, status = 'investigating', "
            "updated_at = ? WHERE id = ?",
            (clean, now_ts(), row["id"]),
        )
        add_timeline(conn, int(row["id"]), kind="root_cause", body=clean, author=actor)
        _audit(conn, actor, "root_cause", str(row["number"]), {})
    return get_incident(conn, number)


def link_references(
    conn: sqlite3.Connection,
    number: str,
    *,
    excursion_ref: str | None = None,
    claim_ref: str | None = None,
    work_order_ref: str | None = None,
    actor: str | None = None,
) -> Record:
    """Set or clear the excursion/claim/work-order text references.

    ``None`` leaves a reference untouched; an empty string clears it.
    """
    require_incidents_schema(conn)
    updates: dict[str, str] = {}
    for field, value in (
        ("excursion_ref", excursion_ref),
        ("claim_ref", claim_ref),
        ("work_order_ref", work_order_ref),
    ):
        if value is not None:
            updates[field] = optional_text(value, field=field.replace("_", " "))
    if not updates:
        raise ValidationError("name at least one reference to link")
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        require_not_terminal(row, verb="change references")
        assignments = ", ".join(f"{field} = ?" for field in updates)
        conn.execute(
            f"UPDATE incidents SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608
            (*updates.values(), now_ts(), row["id"]),
        )
        linked = ", ".join(f"{k}={v or '(cleared)'}" for k, v in sorted(updates.items()))
        add_timeline(
            conn,
            int(row["id"]),
            kind="link",
            body=f"References updated: {linked}",
            author=actor,
        )
        _audit(conn, actor, "link", str(row["number"]), dict(updates))
    return get_incident(conn, number)
