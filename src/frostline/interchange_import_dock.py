"""Dock handlers for snapshot import (format version 5).

Doors and carriers are keyed by code, appointments by number. A
retired door, a closed carrier, and a completed, no-show, or
cancelled appointment are terminal: an identical re-import
converges, any rewrite is refused. The detention rate stored on the
appointment travels with the row; detention itself is derived from
departure past the window end and is never imported as a figure.

Validation mirrors the dock service: door kind must suit the
appointment kind, status and event stamps must agree (a loading
truck has arrived, a completed truck has departed, exits that never
put a truck on the door carry no arrival), and holding appointments
(booked, checked in, loading) never overlap on one door. A holding
appointment cannot sit on a retired door or with a closed carrier,
and a truck already on the door cannot sit in maintenance -- the
service refuses to strand it there. A merely booked appointment may
legitimately wait on a maintenance door or with a suspended
carrier, since both can change after booking. Guards yield when the
door or carrier arrived in the same document (restoring history)
or the appointment already exists identically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.dock_reports import (
    APPOINTMENT_KINDS,
    APPOINTMENT_STATUSES,
    CARRIER_STATUSES,
    DOOR_KINDS,
    DOOR_STATUSES,
    HOLDING_STATUSES,
    REFERENCE_KINDS,
)
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _guard_terminal,
    _int,
    _opt_timestamp,
    _reference_pair,
    _terminal_field_upsert,
    _text,
)
from frostline.timeutil import normalize_ts, require_not_future
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_APPOINTMENT_TERMINAL = ("completed", "no_show", "cancelled")
_DOOR_ACCEPTS: dict[str, tuple[str, ...]] = {
    "inbound": ("receive",),
    "outbound": ("ship",),
    "both": ("receive", "ship"),
}


def import_dock_doors(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "site_id", "kind", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="door code")
        status = require_choice(
            _text(row, "status", default="active"), DOOR_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        if (status == "retired") != bool(retired_at):
            raise ValidationError(f"door {code} is {status} but its retired_at disagrees")
        site_code = _text(row, "site_code").strip()
        site_id = None
        site = None
        if site_code:
            site_code = require_code(site_code, field="site_code")
            site = _existing_row(imp.conn, "sites", "code", site_code)
            if site is None:
                raise NotFoundError("site", site_code)
            site_id = int(site["id"])
        values = (
            optional_text(_text(row, "name"), field="door name"),
            site_id,
            require_choice(_text(row, "kind", default="both"), DOOR_KINDS, field="door kind"),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "dock_doors", "code", code)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if (
            site is not None
            and str(site["status"]) == "closed"
            and status != "retired"
            and not imp.was_created("sites", site_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise StateError(f"site {site_code} is closed; doors cannot be added there")
        _terminal_field_upsert(
            imp,
            "dock_doors",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"dock door {code}",
            terminal_statuses=("retired",),
            key_field="code",
            insert_split=5,
        )

    imp._each("dock_doors", rows, handle)


def import_dock_carriers(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "contact_name",
        "contact_email",
        "contact_phone",
        "status",
        "note",
        "closed_at",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="carrier code")
        status = require_choice(
            _text(row, "status", default="active"), CARRIER_STATUSES, field="status"
        )
        closed_at = _opt_timestamp(row, "closed_at")
        if (status == "closed") != bool(closed_at):
            raise ValidationError(f"carrier {code} is {status} but its closed_at disagrees")
        values = (
            require_text(_text(row, "name"), field="carrier name"),
            optional_text(_text(row, "contact_name"), field="contact name"),
            optional_email(_text(row, "contact_email"), field="contact email"),
            optional_text(_text(row, "contact_phone"), field="contact phone", max_length=40),
            status,
            optional_text(_text(row, "note"), field="note"),
            closed_at,
        )
        existing_row = _existing_row(imp.conn, "dock_carriers", "code", code)
        _terminal_field_upsert(
            imp,
            "dock_carriers",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"carrier {code}",
            terminal_statuses=("closed",),
            key_field="code",
            insert_split=6,
        )

    imp._each("dock_carriers", rows, handle)


def _require_events_not_future(**stamps: str) -> None:
    """Actual event stamps are never future; the booked window may be."""
    for field, stamp in stamps.items():
        if stamp:
            require_not_future(stamp, field=field)


def _check_appointment_state(
    number: str,
    *,
    status: str,
    arrived_at: str,
    loading_started_at: str,
    departed_at: str,
    closed_at: str,
) -> None:
    """Status and event stamps must agree, in lifecycle order."""
    if status == "booked" and (arrived_at or loading_started_at or departed_at or closed_at):
        raise ValidationError(f"appointment {number} is booked but carries event stamps")
    if status == "checked_in" and (
        not arrived_at or loading_started_at or departed_at or closed_at
    ):
        raise ValidationError(f"appointment {number} is checked_in but its stamps disagree")
    if status == "loading" and (
        not arrived_at or not loading_started_at or departed_at or closed_at
    ):
        raise ValidationError(f"appointment {number} is loading but its stamps disagree")
    if status == "completed" and (not arrived_at or not departed_at or not closed_at):
        raise ValidationError(
            f"appointment {number} is completed but is missing its arrival, departure, or close"
        )
    if status in ("no_show", "cancelled") and (
        arrived_at or loading_started_at or departed_at or not closed_at
    ):
        raise ValidationError(f"appointment {number} is {status} but its stamps disagree")
    if loading_started_at and loading_started_at < arrived_at:
        raise ValidationError(f"appointment {number} started loading before it arrived")
    if departed_at and departed_at < arrived_at:
        raise ValidationError(f"appointment {number} departed before it arrived")
    if departed_at and loading_started_at and departed_at < loading_started_at:
        raise ValidationError(f"appointment {number} departed before loading started")


def import_dock_appointments(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "door_id",
        "carrier_id",
        "kind",
        "status",
        "window_start",
        "window_end",
        "reference_kind",
        "reference_code",
        "detention_rate_cents_per_minute",
        "arrived_at",
        "loading_started_at",
        "departed_at",
        "closed_at",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="appointment number")
        door_code = require_code(_text(row, "door_code"), field="door_code")
        door = _existing_row(imp.conn, "dock_doors", "code", door_code)
        if door is None:
            raise NotFoundError("dock door", door_code)
        carrier_code = require_code(_text(row, "carrier_code"), field="carrier_code")
        carrier = _existing_row(imp.conn, "dock_carriers", "code", carrier_code)
        if carrier is None:
            raise NotFoundError("carrier", carrier_code)
        kind = require_choice(_text(row, "kind"), APPOINTMENT_KINDS, field="appointment kind")
        if kind not in _DOOR_ACCEPTS[str(door["kind"])]:
            raise ValidationError(
                f"dock door {door_code} is {door['kind']}; it cannot take a {kind} appointment"
            )
        status = require_choice(
            _text(row, "status", default="booked"),
            APPOINTMENT_STATUSES,
            field="status",
        )
        window_start = normalize_ts(_text(row, "window_start"), field="window_start")
        window_end = normalize_ts(_text(row, "window_end"), field="window_end")
        if window_end <= window_start:
            raise ValidationError(f"appointment {number} window end must be after window start")
        reference_kind, reference_code = _reference_pair(row, REFERENCE_KINDS)
        arrived_at = _opt_timestamp(row, "arrived_at")
        loading_started_at = _opt_timestamp(row, "loading_started_at")
        departed_at = _opt_timestamp(row, "departed_at")
        closed_at = _opt_timestamp(row, "closed_at")
        _require_events_not_future(
            arrived_at=arrived_at,
            loading_started_at=loading_started_at,
            departed_at=departed_at,
            closed_at=closed_at,
        )
        _check_appointment_state(
            number,
            status=status,
            arrived_at=arrived_at,
            loading_started_at=loading_started_at,
            departed_at=departed_at,
            closed_at=closed_at,
        )
        values = (
            int(door["id"]),
            int(carrier["id"]),
            kind,
            status,
            window_start,
            window_end,
            reference_kind,
            reference_code,
            require_non_negative_int(
                _int(row, "detention_rate_cents_per_minute"),
                field="detention rate cents per minute",
            ),
            arrived_at,
            loading_started_at,
            departed_at,
            closed_at,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "dock_appointments", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if existing is not None and not identical and imp.on_conflict == "update":
            _guard_terminal(
                existing_row,
                label=f"appointment {number}",
                terminal_statuses=_APPOINTMENT_TERMINAL,
                fields=fields,
                incoming=values,
            )
        fresh_registry = imp.was_created("dock_doors", door_code) or imp.was_created(
            "dock_carriers", carrier_code
        )
        if (
            status in HOLDING_STATUSES
            and not fresh_registry
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            if str(door["status"]) == "retired":
                raise StateError(
                    f"dock door {door_code} is retired; it cannot hold appointment {number}"
                )
            if status in ("checked_in", "loading") and str(door["status"]) != "active":
                raise StateError(
                    f"dock door {door_code} is {door['status']}; "
                    f"appointment {number} cannot be on it"
                )
            if str(carrier["status"]) == "closed":
                raise StateError(
                    f"carrier {carrier_code} is closed; it cannot hold appointment {number}"
                )
        if status in HOLDING_STATUSES and not identical:
            placeholders = ", ".join("?" for _ in HOLDING_STATUSES)
            clash = imp.conn.execute(
                "SELECT number, window_start, window_end "  # noqa: S608
                f"FROM dock_appointments WHERE door_id = ? "
                f"AND status IN ({placeholders}) AND number != ? "
                "AND window_start < ? AND window_end > ? "
                "ORDER BY window_start LIMIT 1",
                (
                    int(door["id"]),
                    *HOLDING_STATUSES,
                    number,
                    window_end,
                    window_start,
                ),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"dock door {door_code} is already booked by "
                    f"{clash['number']} from {clash['window_start']} "
                    f"to {clash['window_end']}"
                )
        _terminal_field_upsert(
            imp,
            "dock_appointments",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"appointment {number}",
            terminal_statuses=_APPOINTMENT_TERMINAL,
            key_field="number",
        )

    imp._each("dock_appointments", rows, handle)
