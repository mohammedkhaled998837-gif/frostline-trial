"""Permit activation: issuing a draft and the acceptor accepting it.

Split from :mod:`frostline.permits` at the size seam; the register
(create/get/list) lives there, issuing and accepting live here,
and ``permits`` re-exports these names so callers see one module.

Issuing holds the chamber against any overlapping live permit and
requires every control confirmed; accepting starts the work and
requires every isolation applied. Both transitions are guarded
updates and audit in-transaction.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.permits_common import (
    _audit,
    _check_chamber_conflict,
    _collapse_name,
    _event,
    _moment,
    _permit_dict,
    _permit_row,
    _require_status,
    _transition,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import parse_ts
from frostline.validation import require_text

__all__ = ["accept_permit", "issue_permit"]


def issue_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Issue a draft: hazards named, controls confirmed, chamber held."""
    require_permits_schema(conn)
    issued_at = _moment(at, field="issued at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("draft",), "issuing")
        if parse_ts(issued_at) >= parse_ts(str(permit["valid_until"])):
            raise StateError(
                f"permit {permit['number']} validity ended {permit['valid_until']}; "
                "it can no longer be issued"
            )
        hazards = conn.execute(
            "SELECT COUNT(*) AS n FROM permit_hazards WHERE permit_id = ?", (permit["id"],)
        ).fetchone()
        if int(hazards["n"]) == 0:
            raise StateError(
                f"permit {permit['number']} names no hazards; assess the work before issuing"
            )
        controls = conn.execute(
            "SELECT COUNT(*) AS n, SUM(confirmed_at = '') AS unconfirmed "
            "FROM permit_controls WHERE permit_id = ?",
            (permit["id"],),
        ).fetchone()
        if int(controls["n"]) == 0:
            raise StateError(
                f"permit {permit['number']} has no controls; add the checklist before issuing"
            )
        if int(controls["unconfirmed"] or 0) > 0:
            raise StateError(
                f"permit {permit['number']} has {controls['unconfirmed']} unconfirmed "
                "control(s); confirm every control before issuing"
            )
        _check_chamber_conflict(
            conn,
            chamber_id=int(permit["chamber_id"]) if permit["chamber_id"] is not None else None,
            valid_from=str(permit["valid_from"]),
            valid_until=str(permit["valid_until"]),
            exclude_permit_id=int(permit["id"]),
        )
        _transition(
            conn, permit, to_status="issued", assignments="issued_at = ?", params=(issued_at,)
        )
        _event(
            conn,
            int(permit["id"]),
            kind="issued",
            at=issued_at,
            actor_name=str(permit["issuer"]),
        )
        _audit(conn, actor, "permit.issue", permit["number"], {"issued_at": issued_at})
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)


def accept_permit(
    conn: sqlite3.Connection,
    number: str,
    *,
    accepted_by: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """The acceptor accepts an issued permit; the work may start.

    Every isolation point must be applied and the moment must sit
    inside the validity window.
    """
    require_permits_schema(conn)
    accepted_at = _moment(at, field="accepted at")
    with db_module.transaction(conn):
        permit = _permit_row(conn, number)
        _require_status(permit, ("issued",), "accepting")
        clean_by = (
            _collapse_name(require_text(accepted_by, field="accepted by", max_length=80))
            if accepted_by is not None
            else str(permit["acceptor"])
        )
        if clean_by.casefold() != str(permit["acceptor"]).casefold():
            raise ValidationError(
                f"permit {permit['number']} acceptor is {permit['acceptor']!r}; "
                f"{clean_by!r} cannot accept it"
            )
        if parse_ts(accepted_at) < parse_ts(str(permit["valid_from"])):
            raise StateError(f"permit {permit['number']} is not valid until {permit['valid_from']}")
        if parse_ts(accepted_at) >= parse_ts(str(permit["valid_until"])):
            raise StateError(
                f"permit {permit['number']} expired {permit['valid_until']}; "
                "it can no longer be accepted"
            )
        if parse_ts(accepted_at) < parse_ts(str(permit["issued_at"])):
            raise ValidationError(
                f"accepted at {accepted_at} is before issued at {permit['issued_at']}"
            )
        unapplied = conn.execute(
            "SELECT point FROM permit_isolations WHERE permit_id = ? "
            "AND (isolated_at = '' OR restored_at <> '') ORDER BY id",
            (permit["id"],),
        ).fetchall()
        if unapplied:
            names = ", ".join(repr(str(row["point"])) for row in unapplied)
            raise StateError(f"permit {permit['number']} isolation point(s) not applied: {names}")
        _transition(
            conn,
            permit,
            to_status="active",
            assignments="accepted_at = ?",
            params=(accepted_at,),
        )
        _event(conn, int(permit["id"]), kind="accepted", at=accepted_at, actor_name=clean_by)
        _audit(
            conn,
            actor,
            "permit.accept",
            permit["number"],
            {"accepted_at": accepted_at, "accepted_by": clean_by},
        )
        return _permit_dict(conn, _permit_row(conn, str(permit["number"])), children=True)
