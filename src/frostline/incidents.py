"""Incident management: reporting, investigation, and the timeline.

An incident moves ``open`` -> ``investigating`` ->
``awaiting_verification`` -> ``closed`` (or ``cancelled`` from the
first two states). This module owns reporting an incident; lookup,
listing, and timeline notes live in
:mod:`frostline.incidents_queries`, the investigation record
(containment, root cause, references) in
:mod:`frostline.incidents_investigation`, CAPA actions, the
effectiveness gate, and closure in :mod:`frostline.incidents_capa`,
and reports in :mod:`frostline.incidents_reports` — all re-exported
here so callers see one incidents module.

Every mutation appends a timeline entry and an audit record inside
the same write transaction, and state transitions use guarded
updates so two operators racing the same incident cannot both win.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import Record, chamber_row
from frostline.errors import ConflictError, ValidationError
from frostline.incidents_capa import (
    add_action,
    cancel_action,
    cancel_incident,
    close_incident,
    complete_action,
    get_action,
    list_actions,
    mark_awaiting_verification,
    record_effectiveness,
    start_action,
)
from frostline.incidents_common import (
    CATEGORIES,
    SEVERITIES,
    _audit,
    add_timeline,
    clean_ts,
)
from frostline.incidents_schema import require_incidents_schema
from frostline.numbering import next_document_number
from frostline.sites_common import require_site
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import optional_text, require_choice, require_text

__all__ = [
    "add_action",
    "add_timeline_entry",
    "cancel_action",
    "cancel_incident",
    "close_incident",
    "complete_action",
    "create_incident",
    "get_action",
    "get_incident",
    "link_references",
    "list_actions",
    "list_incidents",
    "mark_awaiting_verification",
    "record_containment",
    "record_effectiveness",
    "record_root_cause",
    "start_action",
    "start_investigation",
]


def create_incident(
    conn: sqlite3.Connection,
    *,
    category: str,
    title: str,
    severity: str = "medium",
    description: str = "",
    site_code: str | None = None,
    chamber_code: str | None = None,
    reported_by: str = "",
    occurred_at: str | None = None,
    reported_at: str | None = None,
    containment: str = "",
    excursion_ref: str = "",
    claim_ref: str = "",
    work_order_ref: str = "",
    actor: str | None = None,
) -> Record:
    """Report a new incident in ``open`` status.

    Site and chamber are optional links; when only a chamber is
    named and that chamber belongs to a site, the site is derived.
    Naming a site that disagrees with the chamber's site is a
    conflict, not a silent override. References to excursions,
    claims, and work orders are plain text (see the schema notes).
    """
    require_incidents_schema(conn)
    clean_category = require_choice(category, CATEGORIES, field="category")
    clean_severity = require_choice(severity, SEVERITIES, field="severity")
    clean_title = require_text(title, field="title")
    clean_description = optional_text(description, field="description", max_length=2000)
    clean_reporter = optional_text(reported_by, field="reported by")
    clean_containment = optional_text(containment, field="containment", max_length=2000)
    refs = {
        "excursion_ref": optional_text(excursion_ref, field="excursion reference"),
        "claim_ref": optional_text(claim_ref, field="claim reference"),
        "work_order_ref": optional_text(work_order_ref, field="work order reference"),
    }
    reported = (
        clean_ts(reported_at, field="reported at", not_future=True)
        if reported_at is not None
        else now_ts()
    )
    occurred = (
        clean_ts(occurred_at, field="occurred at", not_future=True)
        if occurred_at is not None
        else reported
    )
    if parse_ts(occurred) > parse_ts(reported):
        raise ValidationError("occurred at must not be after reported at")
    with db_module.transaction(conn):
        site_id: int | None = None
        chamber_id: int | None = None
        if chamber_code is not None:
            chamber = chamber_row(conn, chamber_code)
            chamber_id = int(chamber["id"])
            chamber_site = chamber["site_id"]
            if site_code is not None:
                site = require_site(conn, site_code)
                if chamber_site is not None and int(chamber_site) != int(site["id"]):
                    raise ConflictError(
                        f"chamber {chamber['code']} belongs to a different site than {site['code']}"
                    )
                site_id = int(site["id"])
            elif chamber_site is not None:
                site_id = int(chamber_site)
        elif site_code is not None:
            site_id = int(require_site(conn, site_code)["id"])
        number = next_document_number(conn, prefix="INC", table="incidents")
        moment = now_ts()
        cursor = conn.execute(
            "INSERT INTO incidents (number, category, severity, status, title, "
            "description, site_id, chamber_id, reported_by, occurred_at, "
            "reported_at, containment, excursion_ref, claim_ref, work_order_ref, "
            "created_at, updated_at) VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                clean_category,
                clean_severity,
                clean_title,
                clean_description,
                site_id,
                chamber_id,
                clean_reporter,
                occurred,
                reported,
                clean_containment,
                refs["excursion_ref"],
                refs["claim_ref"],
                refs["work_order_ref"],
                moment,
                moment,
            ),
        )
        incident_id = int(cursor.lastrowid or 0)
        add_timeline(
            conn,
            incident_id,
            kind="status",
            body=f"Incident reported ({clean_category}, {clean_severity}): {clean_title}",
            author=clean_reporter or actor,
            entry_at=reported,
        )
        if clean_containment:
            add_timeline(
                conn,
                incident_id,
                kind="containment",
                body=clean_containment,
                author=clean_reporter or actor,
                entry_at=reported,
            )
        detail = {"category": clean_category, "severity": clean_severity}
        _audit(conn, actor, "create", number, detail)
    return get_incident(conn, number)


# Lookup, listing, and timeline notes live in ``incidents_queries``
# (split for size); re-exported here so callers see one module.
# Imported before the investigation record below, which reads
# ``get_incident`` back from this module at import time.
from frostline.incidents_queries import (  # noqa: E402, I001
    add_timeline_entry,
    get_incident,
    list_incidents,
)

# Investigation record lives in ``incidents_investigation`` (split
# for size); re-exported here so callers see one incidents module.
from frostline.incidents_investigation import (  # noqa: E402
    link_references,
    record_containment,
    record_root_cause,
    start_investigation,
)
