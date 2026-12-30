"""Incident handlers for snapshot import (format version 11).

Incidents are keyed by number, timeline entries by incident,
entry time, kind, and body (consumed one-for-one, since the
append-only ledger can hold identical entries), and CAPA actions
by incident, description, and due date. A closed or cancelled
incident is terminal: an identical re-import converges, any
rewrite is refused, and new actions cannot land under a
pre-existing finished incident. Timeline notes are the one
exception the service itself allows after closure (late
evidence), so a new entry under a finished incident must be a
note; automatic lifecycle entries are history and converge
identical-only. Validation mirrors the incident service.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.incidents_common import (
    ACTION_KINDS,
    ACTION_STATUSES,
    CATEGORIES,
    EFFECTIVENESS_RESULTS,
    SEVERITIES,
    STATUSES,
    TERMINAL_STATUSES,
    TIMELINE_KINDS,
)
from frostline.interchange_import_common import (
    _check_stamps,
    _consumed_existing,
    _existing_row,
    _guard_numbered_parent,
    _history_field_upsert,
    _opt_date,
    _opt_timestamp,
    _optional_code,
    _parent_row,
    _required_timestamp,
    _resolve_code_optional,
    _stamped_upsert,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _incident_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "incident_number"), field="incident number")
    return _parent_row(imp.conn, "incidents", "number", number, "incident")


def _guard_action_child(
    imp: _Importer,
    incident: Any,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    _guard_numbered_parent(
        imp, "incidents", "incident", incident, TERMINAL_STATUSES, existing_row, fields, values
    )


def import_incidents(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "category",
        "severity",
        "status",
        "title",
        "description",
        "site_id",
        "chamber_id",
        "reported_by",
        "occurred_at",
        "reported_at",
        "containment",
        "root_cause",
        "excursion_ref",
        "claim_ref",
        "work_order_ref",
        "effectiveness_result",
        "effectiveness_note",
        "effectiveness_checked_by",
        "effectiveness_checked_at",
        "closed_at",
        "closure_note",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="incident number")
        status = require_choice(_text(row, "status", default="open"), STATUSES, field="status")
        site_code = _optional_code(row, "site_code")
        chamber_code = _optional_code(row, "chamber_code")
        site_id = _resolve_code_optional(imp.conn, "sites", "site", site_code)
        chamber_id = _resolve_code_optional(imp.conn, "chambers", "chamber", chamber_code)
        if chamber_id is not None:
            chamber = _parent_row(imp.conn, "chambers", "code", chamber_code, "chamber")
            chamber_site = chamber["site_id"]
            if site_id is not None and chamber_site is not None and int(chamber_site) != site_id:
                raise ValidationError(
                    f"incident {number} names site {site_code} but chamber "
                    f"{chamber_code} belongs to another site"
                )
        occurred_at = _required_timestamp(row, "occurred_at")
        reported_at = _required_timestamp(row, "reported_at")
        if occurred_at > reported_at:
            raise ValidationError(f"incident {number} occurred after it was reported")
        effectiveness = _text(row, "effectiveness_result").strip().lower()
        if effectiveness:
            effectiveness = require_choice(
                effectiveness, EFFECTIVENESS_RESULTS, field="effectiveness result"
            )
        stamps = {
            "effectiveness_checked_at": _opt_timestamp(row, "effectiveness_checked_at"),
            "closed_at": _opt_timestamp(row, "closed_at"),
        }
        if bool(effectiveness) != bool(stamps["effectiveness_checked_at"]):
            raise ValidationError(
                f"incident {number} effectiveness result and checked stamp disagree"
            )
        if status == "closed" and effectiveness != "pass":
            raise ValidationError(
                f"incident {number} is closed without a passed effectiveness check"
            )
        if status == "awaiting_verification" and effectiveness == "pass":
            raise ValidationError(f"incident {number} passed effectiveness but was never closed")
        _check_stamps(
            f"incident {number}",
            status,
            stamps,
            {"closed_at": ("closed",)},
        )
        cancel_reason = optional_text(
            _text(row, "cancel_reason"), field="cancel reason", max_length=1000
        )
        if (status == "cancelled") != bool(cancel_reason):
            raise ValidationError(f"incident {number} is {status} but its cancel reason disagrees")
        values = (
            require_choice(_text(row, "category"), CATEGORIES, field="category"),
            require_choice(_text(row, "severity", default="medium"), SEVERITIES, field="severity"),
            status,
            require_text(_text(row, "title"), field="title"),
            optional_text(_text(row, "description"), field="description", max_length=2000),
            site_id,
            chamber_id,
            optional_text(_text(row, "reported_by"), field="reported by"),
            occurred_at,
            reported_at,
            optional_text(_text(row, "containment"), field="containment", max_length=2000),
            optional_text(_text(row, "root_cause"), field="root cause", max_length=2000),
            optional_text(_text(row, "excursion_ref"), field="excursion reference"),
            optional_text(_text(row, "claim_ref"), field="claim reference"),
            optional_text(_text(row, "work_order_ref"), field="work order reference"),
            effectiveness,
            optional_text(
                _text(row, "effectiveness_note"), field="effectiveness note", max_length=1000
            ),
            optional_text(_text(row, "effectiveness_checked_by"), field="checked by"),
            stamps["effectiveness_checked_at"],
            stamps["closed_at"],
            optional_text(_text(row, "closure_note"), field="closure note", max_length=1000),
            cancel_reason,
        )
        existing_row = _existing_row(imp.conn, "incidents", "number", number)
        numbered_upsert(
            imp,
            "incidents",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"incident {number}",
            terminal_statuses=TERMINAL_STATUSES,
        )

    imp._each("incidents", rows, handle)


def import_incident_timeline(imp: _Importer, rows: list[Any]) -> None:
    fields = ("kind", "body", "author", "entry_at", "created_at")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        incident = _incident_parent(imp, row)
        kind = require_choice(_text(row, "kind", default="note"), TIMELINE_KINDS, field="kind")
        body = require_text(_text(row, "body"), field="timeline entry", max_length=2000)
        entry_at = _required_timestamp(row, "entry_at")
        if entry_at < str(incident["occurred_at"]):
            raise ValidationError(
                f"timeline entry at {entry_at} predates incident "
                f"{incident['number']} occurring at {incident['occurred_at']}"
            )
        values = (
            kind,
            body,
            optional_text(_text(row, "author"), field="author"),
            entry_at,
            _timestamp(row, "created_at"),
        )
        candidates = imp.conn.execute(
            "SELECT * FROM incident_timeline WHERE incident_id = ? "
            "AND kind = ? AND body = ? AND author = ? AND entry_at = ? "
            "AND created_at = ? ORDER BY id",
            (int(incident["id"]), *values),
        ).fetchall()
        key = (int(incident["id"]), *values)
        existing_row = _consumed_existing(consumed, key, list(candidates))
        existing = int(existing_row["id"]) if existing_row is not None else None
        if (
            existing is None
            and str(incident["status"]) in TERMINAL_STATUSES
            and not imp.was_created("incidents", str(incident["number"]))
            and kind != "note"
        ):
            raise StateError(
                f"incident {incident['number']} is {incident['status']}; "
                "only late-evidence notes can be added to it"
            )
        _history_field_upsert(
            imp,
            "incident_timeline",
            f"{incident['number']}@{entry_at}/{kind}",
            existing_row,
            table="incident_timeline",
            fields=fields,
            values=values,
            insert_prefix=("incident_id",),
            insert_values=(int(incident["id"]), *values),
            label=f"timeline entry on {incident['number']}",
        )

    imp._each("incident_timeline", rows, handle)


def import_incident_actions(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "kind",
        "owner",
        "status",
        "completed_at",
        "completion_note",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        incident = _incident_parent(imp, row)
        description = require_text(
            _text(row, "description"), field="action description", max_length=1000
        )
        due_date = _opt_date(row, "due_date")
        if not due_date:
            raise ValidationError("due_date must be a date like 2026-12-26")
        status = require_choice(
            _text(row, "status", default="open"), ACTION_STATUSES, field="status"
        )
        completed_at = _opt_timestamp(row, "completed_at")
        cancel_reason = optional_text(
            _text(row, "cancel_reason"), field="cancel reason", max_length=1000
        )
        if (status == "completed") != bool(completed_at):
            raise ValidationError(
                f"action {description!r} is {status} but its completed stamp disagrees"
            )
        if (status == "cancelled") != bool(cancel_reason):
            raise ValidationError(
                f"action {description!r} is {status} but its cancel reason disagrees"
            )
        values = (
            require_choice(_text(row, "kind"), ACTION_KINDS, field="kind"),
            require_text(_text(row, "owner"), field="action owner"),
            status,
            completed_at,
            optional_text(_text(row, "completion_note"), field="completion note", max_length=1000),
            cancel_reason,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM incident_actions WHERE incident_id = ? "
            "AND description = ? AND due_date = ?",
            (int(incident["id"]), description, due_date),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_action_child(imp, incident, existing_row, fields, values)
        _stamped_upsert(
            imp,
            "incident_actions",
            f"{incident['number']}/{description}@{due_date}",
            existing,
            row=row,
            table="incident_actions",
            fields=fields,
            values=values,
            insert_prefix=("incident_id", "description", "due_date"),
            prefix_values=(int(incident["id"]), description, due_date),
        )

    imp._each("incident_actions", rows, handle)


def validate_incident_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge the closure gate for incidents this import created.

    Closure is derived from the evidence, never asserted: a
    restored closed incident needs a root cause, no open actions,
    and at least one completed action, and one awaiting
    verification needs the same with no passed check yet.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("incidents", number):
            continue
        incident = _existing_row(imp.conn, "incidents", "number", number)
        if incident is None or str(incident["status"]) not in (
            "closed",
            "awaiting_verification",
        ):
            continue
        counts = imp.conn.execute(
            "SELECT "
            "SUM(status IN ('open', 'in_progress')) AS open_actions, "
            "SUM(status = 'completed') AS completed_actions "
            "FROM incident_actions WHERE incident_id = ?",
            (int(incident["id"]),),
        ).fetchone()
        problems = []
        if not str(incident["root_cause"]):
            problems.append("no root cause")
        if counts is None or not counts["completed_actions"]:
            problems.append("no completed action")
        if counts is not None and counts["open_actions"]:
            problems.append("actions still open")
        if problems:
            imp.errors.append(
                {
                    "entity": "incidents",
                    "key": number,
                    "error": f"incident {number} is {incident['status']} but "
                    + ", ".join(problems),
                }
            )
