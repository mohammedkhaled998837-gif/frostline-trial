"""Shared site lookups and constants.

Site CRUD lives in :mod:`frostline.sites`, reporting in
:mod:`frostline.sites_reports`, and transfer writing in
:mod:`frostline.sites_transfers`; the pieces all three need — status
vocabulary, site lookup, record enrichment, audit — live here so the
dependency direction stays one-way.
"""

from __future__ import annotations

import sqlite3
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import now_ts
from frostline.validation import add_filter, optional_text, require_code, require_text

SITE_STATUSES = ("active", "inactive", "closed")
OPEN_TRANSFER_STATUSES = ("draft", "dispatched", "partially_received")


def audit_site(
    conn: sqlite3.Connection,
    actor: str | None,
    action: str,
    entity_id: int,
    detail: dict[str, Any],
    *,
    entity: str = "site",
) -> None:
    audit.record(conn, actor, action, entity, entity_id, detail)


def require_timezone(value: str) -> str:
    """Validate an IANA timezone label such as ``Africa/Cairo``."""
    cleaned = require_text(value, field="timezone", max_length=64)
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError(
            f"timezone must be an IANA name like UTC or Europe/Berlin, got {value!r}"
        ) from None
    return cleaned


def require_site(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a site row by code (any case) or raise NotFoundError."""
    normalized = require_code(code, field="site code")
    row = fetch_one(conn, "SELECT * FROM sites WHERE code = ?", (normalized,))
    if row is None:
        raise NotFoundError("site", normalized)
    return row


def site_filter(
    conn: sqlite3.Connection,
    clauses: list[str],
    params: list[object],
    site_code: str | None,
    *,
    column: str = "site_id",
) -> None:
    """Append the site clause when a site filter is given."""
    add_filter(
        clauses,
        params,
        f"{column} = ?",
        int(require_site(conn, site_code)["id"]) if site_code is not None else None,
    )


def open_site_id(conn: sqlite3.Connection, site_code: str | None, *, noun: str) -> int | None:
    """Id of the named site, refusing a closed one; None stays None."""
    if site_code is None:
        return None
    site = require_site(conn, site_code)
    if site["status"] == "closed":
        raise StateError(f"site {site['code']} is closed; {noun} cannot be added there")
    return int(site["id"])


def active_site_id(conn: sqlite3.Connection, site_code: str | None, *, refusal: str) -> int | None:
    """Id of the named site, refusing any non-active one; None stays None.

    ``refusal`` is the caller's tail for the state error (``permits
    cannot be issued there``, ``visits cannot be booked there``), so
    each domain keeps its own wording over one lookup.
    """
    if site_code is None:
        return None
    normalized = require_code(site_code, field="site code")
    row = conn.execute("SELECT id, status FROM sites WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("site", normalized)
    if str(row["status"]) != "active":
        raise StateError(f"site {normalized} is {row['status']}; {refusal}")
    return int(row["id"])


def linked_id(
    conn: sqlite3.Connection, code: str | None, table: str, entity: str, dead: str | None
) -> int | None:
    """Resolve a chamber/site code to its id, refusing dead locations.

    Blank or ``None`` stays ``None`` (the link is optional); a named
    code must exist and, when ``dead`` names a terminal status
    (``decommissioned`` chamber, ``closed`` site), must not be in it.
    ``table``/``entity``/``dead`` are internal constants from the
    owning registry, never operator input. List filters pass
    ``dead=None`` so history at a dead location stays findable.
    """
    if code is None or not code.strip():
        return None
    normalized = require_code(code, field=f"{entity} code")
    table = sql_identifier(table, field="table")
    sql = f"SELECT id, status FROM {table} WHERE code = ?"  # noqa: S608
    row = conn.execute(sql, (normalized,)).fetchone()
    if row is None:
        raise NotFoundError(entity, normalized)
    if dead is not None and row["status"] == dead:
        raise StateError(f"{entity} {normalized} is {dead}")
    return int(row["id"])


def insert_coded_register(
    conn: sqlite3.Connection,
    table: str,
    *,
    noun: str,
    code: str,
    name: str,
    name_field: str,
    site_id: int | None,
    kind: str,
    note: str | None,
) -> None:
    """Insert one code-keyed register row (dock door, yard spot).

    Both registers share the column shape and the duplicate-code
    refusal; ``table`` and ``noun`` are internal constants from the
    owning registry, never operator input.
    """
    table = sql_identifier(table, field="register table")
    existing = fetch_one(conn, f"SELECT id FROM {table} WHERE code = ?", (code,))  # noqa: S608
    if existing is not None:
        raise ConflictError(f"{noun} {code} already exists")
    conn.execute(
        f"INSERT INTO {table} (code, name, site_id, kind, note, created_at) "  # noqa: S608
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            code,
            optional_text(name, field=name_field),
            site_id,
            kind,
            optional_text(note, field="note"),
            now_ts(),
        ),
    )


def site_row_by_id(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row:
    row = fetch_one(conn, "SELECT * FROM sites WHERE id = ?", (site_id,))
    if row is None:
        raise NotFoundError("site", site_id)
    return row


def enrich_site(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    counts = conn.execute(
        "SELECT COUNT(*) AS chambers, "
        "COALESCE(SUM(status = 'active'), 0) AS active_chambers "
        "FROM chambers WHERE site_id = ?",
        (row["id"],),
    ).fetchone()
    record["chamber_count"] = int(counts["chambers"])
    record["active_chamber_count"] = int(counts["active_chambers"])
    return record
