"""Incident lookup, listing, and timeline notes.

Split from :mod:`frostline.incidents` for size; ``get_incident``,
``list_incidents``, and ``add_timeline_entry`` are re-exported
there so callers see one incidents module.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record, chamber_filter
from frostline.errors import ValidationError
from frostline.incidents_capa import list_actions
from frostline.incidents_common import (
    CATEGORIES,
    INCIDENT_SELECT,
    SEVERITIES,
    STATUSES,
    TIMELINE_KINDS,
    _audit,
    add_timeline,
    clean_ts,
    incident_dict,
    incident_row,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.sites_common import site_filter
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import (
    optional_text,
    pagination_params,
    require_choice,
    require_text,
    status_search_clauses,
    where_clause,
)


def get_incident(conn: sqlite3.Connection, number: str) -> Record:
    """One incident with its timeline and CAPA actions attached."""
    require_incidents_schema(conn)
    row = incident_row(conn, number)
    record = incident_dict(row)
    record["timeline"] = [
        incident_dict(entry)
        for entry in conn.execute(
            "SELECT * FROM incident_timeline WHERE incident_id = ? ORDER BY entry_at, id",
            (row["id"],),
        )
    ]
    record["actions"] = list_actions(conn, str(row["number"]))
    return record


def list_incidents(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    site_code: str | None = None,
    chamber_code: str | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    require_incidents_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=STATUSES,
        field="incident status",
        search=search,
        search_columns=("i.number", "i.title", "i.description"),
        status_column="i.status",
    )
    if category is not None:
        clauses.append("i.category = ?")
        params.append(require_choice(category, CATEGORIES, field="category"))
    if severity is not None:
        clauses.append("i.severity = ?")
        params.append(require_choice(severity, SEVERITIES, field="severity"))
    site_filter(conn, clauses, params, site_code, column="i.site_id")
    chamber_filter(conn, clauses, params, chamber_code, column="i.chamber_id")
    rows = conn.execute(
        f"{INCIDENT_SELECT}{where_clause(clauses)} "
        "ORDER BY i.occurred_at DESC, i.id DESC LIMIT ? OFFSET ?",
        (*params, *pagination_params(limit, offset)),
    )
    return [incident_dict(row) for row in rows]


def add_timeline_entry(
    conn: sqlite3.Connection,
    number: str,
    *,
    body: str,
    kind: str = "note",
    author: str = "",
    entry_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Append an operator note to the timeline.

    Allowed on terminal incidents too: late evidence belongs on the
    record even after closure.
    """
    require_incidents_schema(conn)
    clean_body = require_text(body, field="timeline entry", max_length=2000)
    clean_kind = require_choice(kind, TIMELINE_KINDS, field="timeline kind")
    if clean_kind != "note":
        raise ValidationError(
            "timeline entries recorded by hand are notes; lifecycle entries "
            "are written by the transitions themselves"
        )
    clean_author = optional_text(author, field="author")
    moment = (
        clean_ts(entry_at, field="entry at", not_future=True) if entry_at is not None else now_ts()
    )
    with db_module.transaction(conn):
        row = incident_row(conn, number)
        if parse_ts(moment) < parse_ts(str(row["occurred_at"])):
            raise ValidationError("timeline entry must not precede the incident")
        add_timeline(
            conn,
            int(row["id"]),
            kind=clean_kind,
            body=clean_body,
            author=clean_author or actor,
            entry_at=moment,
        )
        conn.execute("UPDATE incidents SET updated_at = ? WHERE id = ?", (now_ts(), row["id"]))
        _audit(conn, actor, "timeline.add", str(row["number"]), {"kind": clean_kind})
    return get_incident(conn, number)
