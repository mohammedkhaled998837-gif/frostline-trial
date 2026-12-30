"""Container holds: which boxes must not be handled, and why.

A container hold is the register entry behind a simple operator
question -- may this container be stuffed, stripped, sealed, or
released for loading today? Placing a hold records the category
(safety, damage, contamination, customs, inspection,
documentation, other), how severe the finding is (minor, major,
critical), why the box was fenced off, an optional note, and an
optional review date. It is the cargo fence; the vehicle hold is
the separate roadworthiness fence on dispatching the equipment,
and retiring the vehicle is the end-of-life state. Placing a
container hold never retires, dispatches, moves, or reassigns
anything by itself. At most one hold per container is
``active``; placing a second is a conflict naming the hold
already in force. Releasing keeps the row for history, with who
released it and why, and frees the container for a later hold.
A released hold cannot change.

The container is keyed by plate text, the identifier the yard
register uses for its container and reefer-container equipment.
When the yard register exists the plate must name a real
container (duplicate twins, a non-canonical register plate, an
unknown status, and a plate registered as a trailer or reefer
trailer all fail closed); a retired container takes no new
hold, while rewording or releasing an existing one stays open
as history-keeping. Releasing an orphan hold -- one whose
container the register does not hold -- also stays open, as the
repair path. Stuffing, stripping, sealing, and release services
enforce the register through :func:`refuse_if_container_held`;
a database from before the container-hold migration has no
table and handles containers as before, while corrupt stored
holds fail closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical plate, category, severity, reason, note,
review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one container are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core; this module
keeps the container wording, vocabularies, cleaners, and public
signatures, with the cleaners and field list importable for the
snapshot round. The core register lookup binds the yard register
by its ``plate`` key; the one judgement the core cannot make is
the equipment ``kind``, so this module adds it
(:func:`_require_container_kind`) after the core has judged the
register row itself, keeping register incoherence fail-closed
rather than masked by the kind refusal.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, holds_operations, holds_service
from frostline.containerhold_schema import containerhold_present, require_containerhold_schema
from frostline.db import transaction
from frostline.errors import DatabaseError, StateError
from frostline.holds_common import (
    MAX_ID,
    MAX_NOTE,
    MAX_REASON,
    SEVERITIES,
    STATUSES,
    hold_cleaners,
    hold_fields,
)
from frostline.holidaypack_common import clean_actor
from frostline.schema_common import tables_present
from frostline.validation import require_code
from frostline.yard_reports_presentation import VEHICLE_KINDS, VEHICLE_STATUSES

Connection = sqlite3.Connection

# The yard kinds that are boxes a cargo hold can fence; the
# trailer kinds belong to the vehicle register alone.
CONTAINER_KINDS: tuple[str, ...] = ("container", "reefer_container")

CATEGORIES: tuple[str, ...] = (
    "safety",
    "damage",
    "contamination",
    "customs",
    "inspection",
    "documentation",
    "other",
)
FIELDS = hold_fields("container_plate", "category", "severity", "reason", "note", "review_by")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_container_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_container_held",
    "release_hold",
    "update_hold",
]

_CLEANERS = hold_cleaners(
    label="container hold",
    incoherent_label="container hold",
    categories=CATEGORIES,
    code_field="container_plate",
    code_label="container plate",
    fields=FIELDS,
)
# The snapshot importer binds the same cleaners by name.
_clean_reason = _CLEANERS.reason
_clean_note = _CLEANERS.note
_clean_review_by = _CLEANERS.review_by
_clean_id = _CLEANERS.id
_clean_category = _CLEANERS.category
_clean_severity = _CLEANERS.severity


_SPEC = holds_service.hold_register(
    table="container_holds",
    code_field="container_plate",
    code_label="container plate",
    label="container hold",
    key_noun="container",
    register_noun="container",
    hold_kind="cargo",
    refuse_tail="the container must not be stuffed, stripped, sealed, or released",
    status_label="container hold status",
    # Yard equipment keys by plate, not code; the kind
    # judgement the core cannot make is added by
    # _require_container_kind below (see the module docstring).
    register_table="yard_vehicles",
    register_key="plate",
    register_statuses=VEHICLE_STATUSES,
    blocked_status="retired",
    judge_all_rows=True,
    require_schema=require_containerhold_schema,
    schema_present=containerhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("container_hold", "container_hold"),
)


def _require_container_kind(conn: Connection, plate: str) -> None:
    """When the yard register exists, the plate must name a container.

    The core register lookup has already judged the row itself
    (existence, duplicate twins, canonical plate, known status,
    retired for writes) by the time this runs, so register
    incoherence is never masked by the kind refusal. A plate
    registered as other equipment is not a container at all, so
    it is refused rather than fenced; an unknown kind is
    incoherent. The plate is already canonical when this runs.
    """
    if not tables_present(conn, ("yard_vehicles",)):
        return
    rows = conn.execute(
        "SELECT kind FROM yard_vehicles WHERE plate = ?",
        (plate,),
    ).fetchall()
    if not rows:
        return
    kind = rows[0]["kind"]
    if kind not in VEHICLE_KINDS:
        raise DatabaseError(f"container {plate} is incoherent: unknown kind {kind!r}")
    if kind not in CONTAINER_KINDS:
        raise StateError(
            f"container {plate} is registered as a {kind}, not a container; "
            "container holds fence boxes, not trailers"
        )


def refuse_if_container_held(conn: Connection, container_plate: str) -> None:
    """Refuse handling a container under a hold.

    For stuffing, stripping, sealing, and release services to
    call inside their transaction. A database from before the
    container-hold migration has no table and handles
    containers as before; when the table exists its rows are
    judged fail-closed, so a corrupt stored hold blocks rather
    than vanishing. The plate is judged and canonicalised here,
    so a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, container_plate)


def place_hold(
    conn: Connection,
    container_plate: str,
    reason: str,
    *,
    category: str = "safety",
    severity: str = "major",
    note: str | None = None,
    review_by: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Place a cargo hold on one container (see module docstring)."""
    # The caller's fields are judged before the register, so a
    # bad reason or date is a validation error even when the
    # container is unknown, a trailer, or retired; the core
    # then re-judges everything inside its transaction.
    require_containerhold_schema(conn)
    cleaned_plate = require_code(container_plate, field="container plate")
    _clean_category(category)
    _clean_severity(severity)
    _clean_reason(reason)
    _clean_note(note)
    _clean_review_by(review_by)
    clean_actor(actor)
    # The register and kind judgements and the insert share one
    # write transaction: a container retired, removed, or
    # re-registered as other equipment between the check and
    # the write must not take the new hold. The core judges the
    # register row first, so its incoherence is never masked by
    # the kind refusal.
    with transaction(conn):
        holds_service.require_register(_SPEC, conn, cleaned_plate, for_write=True)
        _require_container_kind(conn, cleaned_plate)
        return holds_service.place_hold(
            _SPEC,
            conn,
            container_plate,
            reason,
            category=category,
            severity=severity,
            note=note,
            review_by=review_by,
            actor=actor,
        )


# Release binds shared (no kind judgement: orphan release is
# the repair path); get/update stay explicit, wrapped by it.
# List/check bind code operations, judgement in their cores;
# bound place discarded -- place_hold judges kind in-txn.
_OPS = holds_service.hold_operations(_SPEC)
release_hold = _OPS.release_hold


def _list_core(
    spec: holds_service.HoldRegister,
    conn: Connection,
    *,
    code: str | None = None,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    shown = holds_service.list_holds(
        spec,
        conn,
        code=code,
        status=status,
        category=category,
        severity=severity,
        limit=limit,
        offset=offset,
    )
    # Kind judgement covers every grouped plate, not only
    # the page shown; presented plates are canonical.
    plates = conn.execute("SELECT DISTINCT container_plate FROM container_holds").fetchall()
    for row in plates:
        _require_container_kind(conn, row["container_plate"])
    return shown


def _check_core(spec: holds_service.HoldRegister, conn: Connection, code: str) -> dict[str, Any]:
    shown = holds_service.check_hold(spec, conn, code)
    _require_container_kind(conn, shown["container_plate"])
    return shown


_CODE_OPS = holds_operations.hold_code_operations(
    _SPEC,
    code_param="container_plate",
    place=holds_service.place_hold,
    check_name="check_container_hold",
    list_=_list_core,
    default_category="safety",
    check=_check_core,
)
list_holds = _CODE_OPS.list_holds
check_container_hold = _CODE_OPS.check_hold


def get_hold(conn: Connection, hold_id: int) -> dict[str, Any]:
    """One container hold by id, whatever its status."""
    shown = _OPS.get_hold(conn, hold_id)
    _require_container_kind(conn, shown["container_plate"])
    return shown


def update_hold(
    conn: Connection,
    hold_id: int,
    *,
    reason: str | None = None,
    note: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    review_by: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reword an active hold; ``None`` keeps a field, empty clears note/review."""
    # Caller fields first, then the stored hold and its
    # register entry, so a bad field is a validation error even
    # when the hold is missing, released, or orphaned, and an
    # orphan is refused before anything is written.
    require_containerhold_schema(conn)
    cleaned_id = _clean_id(hold_id)
    clean_actor(actor)
    if reason is not None:
        _clean_reason(reason)
    if note is not None:
        _clean_note(note)
    if category is not None:
        _clean_category(category)
    if severity is not None:
        _clean_severity(severity)
    if review_by is not None:
        _clean_review_by(review_by)
    # As in place_hold, the kind judgement shares the write
    # transaction with the update it guards.
    with transaction(conn):
        shown = _OPS.get_hold(conn, cleaned_id)
        _require_container_kind(conn, shown["container_plate"])
        return _OPS.update_hold(
            conn,
            hold_id,
            reason=reason,
            note=note,
            category=category,
            severity=severity,
            review_by=review_by,
            actor=actor,
        )
