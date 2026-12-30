"""Nonconformance lifecycle: raising, containing, closing, voiding.

The corrective-action half of the workflow lives in
:mod:`frostline.quality_ncr`, which re-exports this module so
callers keep one import. An NCR closes only when every action on
it is closed or cancelled, so "fixed" always traces to verified
work.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.counts_common import resolve_lot
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError
from frostline.quality_common import (
    OPEN_NCR_STATUSES,
    SEVERITIES,
    fetch_all,
    fetch_one,
    insert_nonconformance,
    resolve_chamber,
)
from frostline.quality_schema import require_quality_schema
from frostline.render import row_to_dict, rows_to_dicts
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_positive_int,
    require_text,
)

_audit_ncr = audit.entity_recorder("quality_nonconformance", "quality.ncr")


def _ncr_row(conn: sqlite3.Connection, ncr_id: int) -> sqlite3.Row:
    require_positive_int(ncr_id, field="nonconformance id")
    row = fetch_one(conn, "SELECT * FROM quality_nonconformances WHERE id = ?", (ncr_id,))
    if row is None:
        raise NotFoundError("nonconformance", ncr_id)
    return row


def raise_nonconformance(
    conn: sqlite3.Connection,
    *,
    title: str,
    severity: str,
    description: str | None = None,
    chamber_code: str | None = None,
    lot_reference: str | int | None = None,
    excursion_id: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Raise an NCR by hand (a customer complaint, an auditor's finding).

    ``severity`` is a site-defined label the operator chooses;
    no severity is assumed when it is omitted.
    """
    require_quality_schema(conn)
    clean_title = require_text(title, field="nonconformance title", max_length=300)
    clean_severity = require_choice(severity, SEVERITIES, field="severity")
    clean_description = optional_text(description, field="nonconformance description")
    with transaction(conn):
        chamber_id = (
            int(resolve_chamber(conn, chamber_code)["id"]) if chamber_code is not None else None
        )
        lot_id = int(resolve_lot(conn, lot_reference)["id"]) if lot_reference is not None else None
        if excursion_id is not None:
            require_positive_int(excursion_id, field="excursion id")
            excursion = fetch_one(
                conn, "SELECT chamber_id FROM excursions WHERE id = ?", (excursion_id,)
            )
            if excursion is None:
                raise NotFoundError("excursion", excursion_id)
            if chamber_id is None:
                chamber_id = int(excursion["chamber_id"])
        ncr_id = insert_nonconformance(
            conn,
            source="excursion" if excursion_id is not None else "manual",
            severity=clean_severity,
            title=clean_title,
            description=clean_description,
            raised_by=actor_name(actor),
            chamber_id=chamber_id,
            lot_id=lot_id,
            excursion_id=excursion_id,
        )
    return get_nonconformance(conn, ncr_id)


def get_nonconformance(conn: sqlite3.Connection, ncr_id: int) -> dict[str, Any]:
    require_quality_schema(conn)
    payload = row_to_dict(_ncr_row(conn, ncr_id))
    payload["actions"] = rows_to_dicts(
        fetch_all(
            conn,
            "SELECT * FROM quality_corrective_actions WHERE ncr_id = ? ORDER BY due_date, id",
            (ncr_id,),
        )
    )
    return payload


def contain_nonconformance(
    conn: sqlite3.Connection, ncr_id: int, *, note: str, actor: str | None = None
) -> dict[str, Any]:
    """Record immediate containment (stock held, area closed) on an open NCR."""
    require_quality_schema(conn)
    clean_note = require_text(note, field="containment note")
    with transaction(conn):
        row = _ncr_row(conn, ncr_id)
        if row["status"] != "open":
            raise StateError(
                f"nonconformance {row['number']} is {row['status']}; "
                "only an open one can be contained"
            )
        conn.execute(
            "UPDATE quality_nonconformances SET status = 'contained', "
            "containment_note = ? WHERE id = ?",
            (clean_note, ncr_id),
        )
        _audit_ncr(conn, actor, "contain", ncr_id, {"note": clean_note})
    return get_nonconformance(conn, ncr_id)


def close_nonconformance(
    conn: sqlite3.Connection, ncr_id: int, *, note: str, actor: str | None = None
) -> dict[str, Any]:
    """Close an NCR once every corrective action on it is settled."""
    require_quality_schema(conn)
    clean_note = require_text(note, field="closure note")
    with transaction(conn):
        row = _ncr_row(conn, ncr_id)
        if row["status"] not in OPEN_NCR_STATUSES:
            raise StateError(
                f"nonconformance {row['number']} is {row['status']}; it cannot be closed"
            )
        open_actions = fetch_all(
            conn,
            "SELECT id, title FROM quality_corrective_actions WHERE ncr_id = ? "
            "AND status IN ('open', 'in_progress', 'awaiting_verification')",
            (ncr_id,),
        )
        if open_actions:
            ids = ", ".join(str(action["id"]) for action in open_actions)
            raise StateError(
                f"nonconformance {row['number']} still has open corrective "
                f"action(s) {ids}; verify or cancel them before closing"
            )
        conn.execute(
            "UPDATE quality_nonconformances SET status = 'closed', closed_at = ?, "
            "closed_by = ?, closure_note = ? WHERE id = ?",
            (now_ts(), actor_name(actor), clean_note, ncr_id),
        )
        _audit_ncr(conn, actor, "close", ncr_id, {"note": clean_note})
    return get_nonconformance(conn, ncr_id)


def void_nonconformance(
    conn: sqlite3.Connection, ncr_id: int, *, reason: str, actor: str | None = None
) -> dict[str, Any]:
    """Void an NCR raised in error; only before any action exists."""
    require_quality_schema(conn)
    clean_reason = require_text(reason, field="void reason")
    with transaction(conn):
        row = _ncr_row(conn, ncr_id)
        if row["status"] not in OPEN_NCR_STATUSES:
            raise StateError(
                f"nonconformance {row['number']} is {row['status']}; it cannot be voided"
            )
        actions = fetch_one(
            conn, "SELECT COUNT(*) AS n FROM quality_corrective_actions WHERE ncr_id = ?", (ncr_id,)
        )
        if actions is not None and int(actions["n"]) > 0:
            raise StateError(
                f"nonconformance {row['number']} already has corrective "
                "actions; close it properly instead of voiding"
            )
        conn.execute(
            "UPDATE quality_nonconformances SET status = 'void', closed_at = ?, "
            "closed_by = ?, closure_note = ? WHERE id = ?",
            (now_ts(), actor_name(actor), clean_reason, ncr_id),
        )
        _audit_ncr(conn, actor, "void", ncr_id, {"reason": clean_reason})
    return get_nonconformance(conn, ncr_id)
