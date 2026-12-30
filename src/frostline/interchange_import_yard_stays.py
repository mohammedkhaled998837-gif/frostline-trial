"""Yard stay, move, and temperature-check handlers (version 9).

Stays are keyed by plate and check-in time; moves and checks are
append-only ledgers consumed one-for-one when identical rows
repeat. A departed stay is terminal and its ledger is closed to
new rows unless the stay arrives in the same document. Validation
mirrors the yard service, and coherence replays each touched
stay's move chain spot to spot inside its window, with every
temperature check on the spot occupied at that moment.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.interchange_import_common import (
    _consumed_existing,
    _existing_row,
    _guard_child,
    _history_field_upsert,
    _int,
    _opt_timestamp,
    _optional_code,
    _pick_candidate,
    _resolve_code_optional,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import require_not_future
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_temp_milli,
)
from frostline.yard_registry import MAX_TOLERANCE_MILLI
from frostline.yard_reports import STAY_STATUSES, is_reefer, spot_accepts

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_MOVE_KINDS = ("check_in", "move", "check_out")


def _stay_candidates(imp: _Importer, vehicle_id: int, checked_in_at: str) -> list[Any]:
    return imp.conn.execute(
        "SELECT * FROM yard_stays WHERE vehicle_id = ? AND checked_in_at = ? ORDER BY id",
        (vehicle_id, checked_in_at),
    ).fetchall()


def _resolve_stay(imp: _Importer, row: dict[str, Any]) -> tuple[Any, str]:
    """The stay a move or check names, by plate and check-in."""
    plate = require_code(_text(row, "plate"), field="plate")
    vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
    if vehicle is None:
        raise NotFoundError("yard vehicle", plate)
    checked_in_at = _timestamp(row, "stay_checked_in_at")
    spot_code = require_code(_text(row, "stay_spot_code"), field="stay_spot_code")
    checked_out_at = _opt_timestamp(row, "stay_checked_out_at")
    for candidate in _stay_candidates(imp, int(vehicle["id"]), checked_in_at):
        spot = imp.conn.execute(
            "SELECT code FROM yard_spots WHERE id = ?", (int(candidate["spot_id"]),)
        ).fetchone()
        if (
            spot is not None
            and str(spot["code"]) == spot_code
            and str(candidate["checked_out_at"]) == checked_out_at
        ):
            return candidate, plate
    raise NotFoundError("yard stay", f"{plate} checked in {checked_in_at}")


def _stay_appointment(
    imp: _Importer, plate: str, vehicle: Any, appointment_number: str
) -> int | None:
    """The linked appointment, checked like the yard service."""
    if not appointment_number:
        return None
    appointment = _existing_row(imp.conn, "dock_appointments", "number", appointment_number)
    if appointment is None:
        raise NotFoundError("dock appointment", appointment_number)
    if str(appointment["status"]) in ("completed", "no_show", "cancelled"):
        raise ValidationError(
            f"stay of {plate} links appointment {appointment_number}, "
            f"which is {appointment['status']}"
        )
    carrier_id = vehicle["carrier_id"]
    if (
        appointment["carrier_id"] is not None
        and carrier_id is not None
        and int(appointment["carrier_id"]) != int(carrier_id)
    ):
        raise ValidationError(
            f"stay of {plate} links appointment {appointment_number} of another carrier"
        )
    return int(appointment["id"])


def import_yard_stays(imp: _Importer, rows: list[Any]) -> None:
    fields = ("spot_id", "appointment_id", "status", "checked_out_at", "note")

    def handle(row: dict[str, Any]) -> None:
        plate = require_code(_text(row, "plate"), field="plate")
        vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        if vehicle is None:
            raise NotFoundError("yard vehicle", plate)
        spot_code = require_code(_text(row, "spot_code"), field="spot_code")
        spot = _existing_row(imp.conn, "yard_spots", "code", spot_code)
        if spot is None:
            raise NotFoundError("yard spot", spot_code)
        checked_in_at = require_not_future(_text(row, "checked_in_at"), field="check-in time")
        checked_out_at = _opt_timestamp(row, "checked_out_at")
        if checked_out_at:
            require_not_future(checked_out_at, field="check-out time")
            if checked_out_at < checked_in_at:
                raise ValidationError(
                    f"stay of {plate} checks out {checked_out_at} before "
                    f"it checks in {checked_in_at}"
                )
        status = require_choice(
            _text(row, "status", default="parked"), STAY_STATUSES, field="status"
        )
        if (status == "departed") != bool(checked_out_at):
            raise ValidationError(f"stay of {plate} is {status} but its checked_out_at disagrees")
        if not spot_accepts(str(spot["kind"]), str(vehicle["kind"])):
            raise StateError(
                f"yard spot {spot_code} is a {spot['kind']} spot; "
                f"{vehicle['kind']} {plate} does not belong there"
            )
        appointment_id: int | None = None
        appointment_number = _text(row, "appointment_number").strip().upper()
        if appointment_number:
            appointment = _existing_row(imp.conn, "dock_appointments", "number", appointment_number)
            if appointment is None:
                raise NotFoundError("dock appointment", appointment_number)
            if vehicle["carrier_id"] is not None and int(appointment["carrier_id"]) != int(
                vehicle["carrier_id"]
            ):
                raise ConflictError(
                    f"dock appointment {appointment_number} belongs to another "
                    f"carrier; vehicle {plate} cannot serve it"
                )
            appointment_id = int(appointment["id"])
        values = (
            int(spot["id"]),
            appointment_id,
            status,
            checked_out_at,
            optional_text(_text(row, "note"), field="note"),
        )
        candidates = _stay_candidates(imp, int(vehicle["id"]), checked_in_at)
        existing_row = _pick_candidate(candidates, fields, values)
        existing = int(existing_row["id"]) if existing_row is not None else None
        for parent, entity, code in (
            (vehicle, "yard_vehicles", plate),
            (spot, "yard_spots", spot_code),
        ):
            _guard_child(
                imp,
                parent_entity=entity,
                parent_key=code,
                parent_status=str(parent["status"]),
                terminal_statuses=("retired",),
                label=f"{entity[:-1].replace('_', ' ')} {code} is retired",
                existing_row=existing_row,
                fields=fields,
                incoming=values,
            )
        label = f"yard stay {plate} checked in {checked_in_at}"
        _guard_parked_stay(
            imp,
            plate=plate,
            spot_code=spot_code,
            vehicle=vehicle,
            spot=spot,
            status=status,
            existing=existing,
        )
        _terminal_field_upsert(
            imp,
            "yard_stays",
            f"{plate}@{checked_in_at}",
            existing_row,
            table="yard_stays",
            fields=fields,
            values=values,
            insert_prefix=("vehicle_id", "checked_in_at"),
            insert_suffix=("created_at",),
            insert_split=4,
            insert_values=(
                int(vehicle["id"]),
                checked_in_at,
                *values[:4],
                _timestamp(row, "created_at"),
                values[4],
            ),
            label=label,
            terminal_statuses=("departed",),
        )

    imp._each("yard_stays", rows, handle)


def _guard_ledger_parent(
    imp: _Importer, stay: Any, plate: str, existing_row: Any, label: str
) -> None:
    """New ledger rows need a live stay, or one this import created."""
    if existing_row is not None or str(stay["status"]) != "departed":
        return
    key = f"{plate}@{stay['checked_in_at']}"
    if imp.was_created("yard_stays", key):
        return
    raise StateError(f"{label}; the stay has departed and its ledger is closed")


def import_yard_moves(imp: _Importer, rows: list[Any]) -> None:
    fields = ("from_spot_id", "to_spot_id", "kind", "moved_at", "actor", "note")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        stay, plate = _resolve_stay(imp, row)
        kind = require_choice(_text(row, "kind"), _MOVE_KINDS, field="kind")
        from_code = _optional_code(row, "from_spot_code")
        to_code = _optional_code(row, "to_spot_code")
        if (kind == "check_in") != (not from_code) or (kind == "check_out") != (not to_code):
            raise ValidationError(
                f"yard move {kind} for {plate} must name "
                f"{'no from spot' if kind == 'check_in' else 'a from spot'} and "
                f"{'no to spot' if kind == 'check_out' else 'a to spot'}"
            )
        if from_code and from_code == to_code:
            raise ValidationError(f"yard move for {plate} stays on spot {from_code}")
        from_id = _resolve_code_optional(imp.conn, "yard_spots", "yard spot", from_code)
        to_id = _resolve_code_optional(imp.conn, "yard_spots", "yard spot", to_code)
        vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        if vehicle is None:  # the stay resolved through it
            raise DatabaseError(f"yard vehicle {plate} vanished during move import")
        if to_code:
            spot = _existing_row(imp.conn, "yard_spots", "code", to_code)
            if spot is None:  # resolved above
                raise DatabaseError(f"yard spot {to_code} vanished during move import")
            if not spot_accepts(str(spot["kind"]), str(vehicle["kind"])):
                raise StateError(
                    f"yard spot {to_code} is a {spot['kind']} spot; "
                    f"{vehicle['kind']} {plate} does not belong there"
                )
        moved_at = require_not_future(_text(row, "moved_at"), field="moved_at")
        if moved_at < str(stay["checked_in_at"]) or (
            stay["checked_out_at"] and moved_at > str(stay["checked_out_at"])
        ):
            raise ValidationError(
                f"yard move for {plate} at {moved_at} falls outside its stay window"
            )
        if kind == "check_in" and moved_at != str(stay["checked_in_at"]):
            raise ValidationError(f"check-in move for {plate} disagrees with its stay")
        if kind == "check_out" and moved_at != str(stay["checked_out_at"]):
            raise ValidationError(f"check-out move for {plate} disagrees with its stay")
        values = (
            from_id,
            to_id,
            kind,
            moved_at,
            actor_name(_text(row, "actor")),
            optional_text(_text(row, "note"), field="note"),
        )
        key = (int(stay["id"]), *values)
        candidates = imp.conn.execute(
            "SELECT * FROM yard_moves WHERE stay_id = ? AND from_spot_id IS ? "
            "AND to_spot_id IS ? AND kind = ? AND moved_at = ? "
            "AND actor = ? AND note = ? ORDER BY id",
            key,
        ).fetchall()
        existing_row = _consumed_existing(consumed, key, candidates)
        label = f"yard move {plate}/{kind}@{moved_at}"
        _guard_ledger_parent(imp, stay, plate, existing_row, label)
        _history_field_upsert(
            imp,
            "yard_moves",
            f"{plate}@{stay['checked_in_at']}/{kind}@{moved_at}",
            existing_row,
            table="yard_moves",
            fields=fields,
            values=values,
            insert_prefix=("stay_id", "vehicle_id"),
            insert_values=(int(stay["id"]), int(vehicle["id"]), *values),
            label=label,
        )

    imp._each("yard_moves", rows, handle)


def import_yard_temp_checks(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "spot_id",
        "checked_at",
        "temp_milli",
        "setpoint_milli",
        "tolerance_milli",
        "deviation_milli",
        "excursion",
        "actor",
        "note",
    )
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        stay, plate = _resolve_stay(imp, row)
        vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        if vehicle is None:  # the stay resolved through it
            raise DatabaseError(f"yard vehicle {plate} vanished during temp-check import")
        if not is_reefer(str(vehicle["kind"])):
            raise StateError(
                f"yard vehicle {plate} is not a reefer; temperature checks do not apply"
            )
        spot_code = require_code(_text(row, "spot_code"), field="spot_code")
        spot = _existing_row(imp.conn, "yard_spots", "code", spot_code)
        if spot is None:
            raise NotFoundError("yard spot", spot_code)
        checked_at = require_not_future(_text(row, "checked_at"), field="checked_at")
        if checked_at < str(stay["checked_in_at"]) or (
            stay["checked_out_at"] and checked_at > str(stay["checked_out_at"])
        ):
            raise ValidationError(
                f"temperature check for {plate} at {checked_at} falls outside its stay window"
            )
        temp = require_temp_milli(_int(row, "temp_milli"), field="temperature")
        setpoint = require_temp_milli(_int(row, "setpoint_milli"), field="setpoint")
        tolerance = require_int_range(
            _int(row, "tolerance_milli"),
            field="tolerance milli",
            minimum=0,
            maximum=MAX_TOLERANCE_MILLI,
        )
        deviation = _int(row, "deviation_milli")
        if deviation != temp - setpoint:
            raise ValidationError(
                f"temperature check for {plate} deviation {deviation} "
                f"disagrees with {temp} - {setpoint}"
            )
        excursion = _int(row, "excursion")
        if excursion not in (0, 1) or bool(excursion) != (abs(deviation) > tolerance):
            raise ValidationError(
                f"temperature check for {plate} excursion flag disagrees "
                "with its deviation and tolerance"
            )
        values = (
            int(spot["id"]),
            checked_at,
            temp,
            setpoint,
            tolerance,
            deviation,
            excursion,
            actor_name(_text(row, "actor")),
            optional_text(_text(row, "note"), field="note"),
        )
        key = (int(stay["id"]), *values)
        candidates = imp.conn.execute(
            "SELECT * FROM yard_temp_checks WHERE stay_id = ? AND spot_id = ? "
            "AND checked_at = ? AND temp_milli = ? AND setpoint_milli = ? "
            "AND tolerance_milli = ? AND deviation_milli = ? "
            "AND excursion = ? AND actor = ? AND note = ? ORDER BY id",
            key,
        ).fetchall()
        existing_row = _consumed_existing(consumed, key, candidates)
        label = f"temperature check {plate}@{checked_at}"
        _guard_ledger_parent(imp, stay, plate, existing_row, label)
        _history_field_upsert(
            imp,
            "yard_temp_checks",
            f"{plate}@{stay['checked_in_at']}/check@{checked_at}",
            existing_row,
            table="yard_temp_checks",
            fields=fields,
            values=values,
            insert_prefix=("vehicle_id", "stay_id"),
            insert_values=(int(vehicle["id"]), int(stay["id"]), *values),
            label=label,
        )

    imp._each("yard_temp_checks", rows, handle)


def validate_yard_coherence(imp: _Importer, stay_rows: list[Any], move_rows: list[Any]) -> None:
    """Replay touched stays' move chains end to end.

    Only stays the document names are judged; a stay with no moves
    in the document keeps whatever ledger it already had, but a
    document that carries moves must carry the whole chain.
    """
    if not move_rows:
        return
    named = {
        (str(row.get("plate", "")).strip().upper(), str(row.get("stay_checked_in_at", "")))
        for row in move_rows
        if isinstance(row, dict)
    }
    for plate, checked_in_at in sorted(named):
        vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        if vehicle is None:
            continue  # the move rows already reported it
        for stay in _stay_candidates(imp, int(vehicle["id"]), checked_in_at):
            _validate_stay_chain(imp, stay, plate)


def _validate_stay_chain(imp: _Importer, stay: Any, plate: str) -> None:
    label = f"yard stay {plate} checked in {stay['checked_in_at']}"
    moves = imp.conn.execute(
        "SELECT * FROM yard_moves WHERE stay_id = ? ORDER BY moved_at, id",
        (int(stay["id"]),),
    ).fetchall()
    problems: list[str] = []
    if not moves or str(moves[0]["kind"]) != "check_in":
        problems.append("has no check-in move")
    current: int | None = None
    for move in moves:
        if move["from_spot_id"] != current:
            problems.append(f"move chain breaks at {move['moved_at']}")
            break
        current = move["to_spot_id"]
    departed = str(stay["status"]) == "departed"
    if departed and (not moves or str(moves[-1]["kind"]) != "check_out"):
        problems.append("is departed but has no check-out move")
    if not departed and moves and str(moves[-1]["kind"]) == "check_out":
        problems.append("is parked but its ledger checks it out")
    if not departed and current != int(stay["spot_id"]):
        problems.append("move chain does not end on its spot")
    if departed and len(moves) >= 2 and int(moves[-2]["to_spot_id"] or 0) != int(stay["spot_id"]):
        problems.append("move chain does not end on its spot")
    for problem in problems:
        imp.errors.append({"entity": "yard_stays", "key": label, "error": f"{label} {problem}"})
    if problems:
        return
    _validate_check_spots(imp, stay, plate, moves)


def _guard_parked_stay(
    imp: _Importer,
    *,
    plate: str,
    spot_code: str,
    vehicle: Any,
    spot: Any,
    status: str,
    existing: int | None,
) -> None:
    """A parked stay needs an active spot and the only parked slot."""
    if status != "parked":
        return
    label = f"yard stay of {plate}"
    if str(vehicle["status"]) == "retired":
        raise StateError(f"{label} is parked but vehicle {plate} is retired")
    if str(spot["status"]) != "active":
        raise StateError(f"{label} is parked on spot {spot_code}, which is {spot['status']}")
    for column, value, what in (
        ("vehicle_id", int(vehicle["id"]), f"vehicle {plate}"),
        ("spot_id", int(spot["id"]), f"spot {spot_code}"),
    ):
        clash = imp.conn.execute(
            f"SELECT id FROM yard_stays WHERE {sql_identifier(column, field='column')} = ? "  # noqa: S608
            "AND status = 'parked' AND id <> ? LIMIT 1",
            (value, existing if existing is not None else -1),
        ).fetchone()
        if clash is not None:
            raise ConflictError(f"{what} already holds a parked stay")


def _validate_check_spots(imp: _Importer, stay: Any, plate: str, moves: list[Any]) -> None:
    """Each check must name the spot occupied at that moment."""
    checks = imp.conn.execute(
        "SELECT * FROM yard_temp_checks WHERE stay_id = ? ORDER BY checked_at, id",
        (int(stay["id"]),),
    ).fetchall()
    for check in checks:
        occupied: int | None = None
        for move in moves:
            if str(move["moved_at"]) <= str(check["checked_at"]):
                occupied = move["to_spot_id"]
        if occupied != int(check["spot_id"]):
            imp.errors.append(
                {
                    "entity": "yard_temp_checks",
                    "key": f"{plate}@{check['checked_at']}",
                    "error": (
                        f"temperature check {plate}@{check['checked_at']} "
                        "names a spot the vehicle did not occupy then"
                    ),
                }
            )
