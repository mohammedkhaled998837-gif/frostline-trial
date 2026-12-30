"""The judgement helpers and bound hold operations.

Split out of :mod:`frostline.holds_service`, which keeps place,
list, check, and the refusal guard and re-exports the names
here, so callers may import them from either module. The
register spec each domain binds lives in
:mod:`frostline.holds_spec` and is re-exported here; this
module owns the fail-closed judgement helpers the operations
share, the get/update/release core, and the bound-operations
factories. It imports only from definition homes, never from
``holds_service``, so the split stays acyclic; the place,
list, and check cores live there and are passed in by the
register modules that bind them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Protocol

from frostline.db import fetch_all, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError, StateError
from frostline.holds_code_operations import CheckCore as CheckCore  # noqa: PLC0414
from frostline.holds_code_operations import CheckHold as CheckHold  # noqa: PLC0414
from frostline.holds_code_operations import HoldCodeOperations as HoldCodeOperations  # noqa: PLC0414
from frostline.holds_code_operations import ListCore as ListCore  # noqa: PLC0414
from frostline.holds_code_operations import ListHolds as ListHolds  # noqa: PLC0414
from frostline.holds_code_operations import PlaceCore as PlaceCore  # noqa: PLC0414
from frostline.holds_code_operations import PlaceHold as PlaceHold  # noqa: PLC0414
from frostline.holds_code_operations import hold_code_operations as hold_code_operations  # noqa: PLC0414
from frostline.holds_common import HoldCleaners as HoldCleaners  # noqa: PLC0414
from frostline.holds_spec import AuditRecorder as AuditRecorder  # noqa: PLC0414
from frostline.holds_spec import Cleaner as Cleaner  # noqa: PLC0414
from frostline.holds_spec import Connection as Connection  # noqa: PLC0414
from frostline.holds_spec import HoldRegister as HoldRegister  # noqa: PLC0414
from frostline.holds_spec import HoldRegisterHead as HoldRegisterHead  # noqa: PLC0414
from frostline.holds_spec import NoteCleaner as NoteCleaner  # noqa: PLC0414
from frostline.holds_spec import Present as Present  # noqa: PLC0414
from frostline.holds_spec import hold_register as hold_register  # noqa: PLC0414
from frostline.holidaypack_common import clean_actor
from frostline.schema_common import tables_present
from frostline.timeutil import creation_stamps, now_ts


def judge_set(spec: HoldRegisterHead, holds: list[dict[str, Any]]) -> None:
    """One keyed code carries at most one active hold."""
    active = sorted(
        (hold for hold in holds if hold["status"] == "active"),
        key=lambda hold: (hold["created_at"], hold["id"]),
    )
    for earlier, later in pairwise(active):
        raise DatabaseError(
            f"{spec.label} row {later['id']} is incoherent: {spec.key_noun} "
            f"{later[spec.code_field]} already has active hold {earlier['id']}"
        )


def row_by_id(spec: HoldRegisterHead, conn: Connection, hold_id: int) -> sqlite3.Row:
    rows = fetch_all(conn, f"{spec.select} WHERE id = ?", (hold_id,))
    if not rows:
        raise NotFoundError(spec.label, hold_id)
    return rows[0]


def holds_for(spec: HoldRegisterHead, conn: Connection, code: str) -> list[dict[str, Any]]:
    """Every hold on one code, presented and judged as a set."""
    if spec.judge_all_rows:
        # Every stored row is judged, not only the rows a code
        # match returns: a hand-restored hold whose code is
        # padded, a blob, or lookalike-padded never matches the
        # code it fences through ``COLLATE NOCASE``, so matching
        # first would let it vanish from check, placing, and the
        # guard while list called it incoherent.
        rows = fetch_all(conn, f"{spec.select} ORDER BY created_at, id", ())
        holds = [
            hold for hold in (spec.present(row) for row in rows) if hold[spec.code_field] == code
        ]
    else:
        rows = fetch_all(
            conn,
            f"{spec.select} WHERE {spec.code_field} = ? COLLATE NOCASE ORDER BY created_at, id",
            (code,),
        )
        holds = [spec.present(row) for row in rows]
    judge_set(spec, holds)
    return holds


def require_register(
    spec: HoldRegisterHead, conn: Connection, code: str, *, for_write: bool
) -> None:
    """When the keyed register exists, the code must be real.

    A register row in the blocked status takes no new hold;
    reads, rewording, and releasing still answer for it, because
    its holds are history.
    """
    if not tables_present(conn, (spec.register_table,)):
        return
    rows = fetch_all(
        conn,
        f"SELECT {spec.register_key}, status FROM {spec.register_table} "  # noqa: S608
        f"WHERE {spec.register_key} = ? COLLATE NOCASE",
        (code,),
    )
    if not rows:
        raise NotFoundError(spec.register_noun, code)
    if len(rows) > 1:
        raise DatabaseError(f"{spec.register_noun} {code} is incoherent: duplicate identity rows")
    if rows[0][spec.register_key] != code:
        # Keys are stored canonical upper-case, so a register row
        # matched only through COLLATE NOCASE is hand-restored
        # corruption, not the entry the caller named.
        raise DatabaseError(
            f"{spec.register_noun} {code} is incoherent: register {spec.register_key} "
            f"{rows[0][spec.register_key]!r} is not canonical"
        )
    status = rows[0]["status"]
    if status not in spec.register_statuses:
        raise DatabaseError(f"{spec.register_noun} {code} is incoherent: unknown status {status!r}")
    if for_write and status == spec.blocked_status:
        raise StateError(
            f"{spec.register_noun} {code} is {spec.blocked_status} "
            f"and takes no new {spec.blocked_phrase}"
        )


def active_hold(spec: HoldRegisterHead, conn: Connection, code: str) -> dict[str, Any] | None:
    active = [hold for hold in holds_for(spec, conn, code) if hold["status"] == "active"]
    return active[0] if active else None


def judged_holds(spec: HoldRegisterHead, conn: Connection) -> list[dict[str, Any]]:
    """Every hold newest first, each code's set and register judged."""
    rows = fetch_all(conn, f"{spec.select} ORDER BY created_at DESC, id DESC", ())
    shown = [spec.present(row) for row in rows]
    by_code: dict[str, list[dict[str, Any]]] = {}
    for hold in shown:
        by_code.setdefault(hold[spec.code_field], []).append(hold)
    for grouped_code, holds in by_code.items():
        judge_set(spec, holds)
        require_register(spec, conn, grouped_code, for_write=False)
    return shown


def place_head(
    spec: HoldRegisterHead,
    conn: Connection,
    code: str,
    cleaned: dict[str, Any],
    cleaned_actor: str,
) -> dict[str, Any]:
    """Place one hold from its cleaned measured fields.

    Schema, code, field, and actor cleaning stay in each
    register, judged before any stored row; ``cleaned`` keys
    are the register's own columns in insert order, constants
    bound in the domain modules, never caller input.
    """
    with transaction(conn):
        require_register(spec, conn, code, for_write=True)
        existing = active_hold(spec, conn, code)
        if existing is not None:
            raise ConflictError(
                f"{spec.register_noun} {code} already has active "
                f"{spec.hold_phrase} {existing['id']} since "
                f"{existing['created_at']} ({existing['reason']})"
            )
        columns = ", ".join(cleaned)
        marks = ", ".join("?" for _ in cleaned)
        cursor = conn.execute(
            f"INSERT INTO {spec.table} ({spec.code_field}, {columns}, "  # noqa: S608
            "status, created_at, created_by, updated_at, updated_by) "
            f"VALUES (?, {marks}, 'active', ?, ?, ?, ?)",
            (code, *cleaned.values(), *creation_stamps(now_ts(), cleaned_actor)),
        )
        hold_id = int(cursor.lastrowid or 0)
        detail = {spec.code_field: code, **cleaned}
        spec.audit(conn, cleaned_actor, "placed", f"{code}/{hold_id}", detail)
        return spec.present(row_by_id(spec, conn, hold_id))


def update_fields(
    spec: HoldRegisterHead,
    conn: Connection,
    hold_id: int,
    *,
    cleaned_actor: str,
    cleaned: dict[str, Any],
    fields: tuple[str, ...],
) -> dict[str, Any]:
    """Reword an active hold's measured fields; ``None`` keeps a field.

    Caller-field cleaning stays in each register, judged
    before any stored row; ``fields`` is the register's own
    column order for the changed list and the UPDATE, bound
    as constants in the domain modules.
    """
    with transaction(conn):
        before = spec.present(row_by_id(spec, conn, hold_id))
        holds_for(spec, conn, before[spec.code_field])
        require_register(spec, conn, before[spec.code_field], for_write=False)
        if before["status"] != "active":
            raise StateError(f"{spec.label} {hold_id} is {before['status']} and cannot change")
        after = {
            **before,
            **{
                field: cleaned[field] if cleaned[field] is not None else before[field]
                for field in fields
            },
        }
        changed = [field for field in fields if before[field] != after[field]]
        if not changed:
            return {**before, "changed": []}
        assignments = ", ".join(f"{field} = ?" for field in fields)
        conn.execute(
            f"UPDATE {spec.table} SET {assignments}, "  # noqa: S608
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (*(after[field] for field in fields), now_ts(), cleaned_actor, hold_id),
        )
        detail = {spec.code_field: before[spec.code_field], "changed": changed}
        spec.audit(conn, cleaned_actor, "updated", f"{before[spec.code_field]}/{hold_id}", detail)
        shown = spec.present(row_by_id(spec, conn, hold_id))
    return {**shown, "changed": changed}


def get_hold(spec: HoldRegisterHead, conn: Connection, hold_id: int) -> dict[str, Any]:
    """One hold by id, whatever its status."""
    spec.require_schema(conn)
    shown = spec.present(row_by_id(spec, conn, spec.clean_id(hold_id)))
    holds_for(spec, conn, shown[spec.code_field])
    require_register(spec, conn, shown[spec.code_field], for_write=False)
    return shown


def update_hold(
    spec: HoldRegister,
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
    spec.require_schema(conn)
    cleaned_id = spec.clean_id(hold_id)
    cleaned_actor = clean_actor(actor)
    # The caller's fields are judged before any stored row, so a
    # bad reason, note, category, severity, or date is a
    # validation error even when the hold is missing, released,
    # or corrupt.
    # Judged in signature order, so a call bad in two fields names
    # the earlier one; the mapping keeps column order for the write.
    cleaned_reason = spec.clean_reason(reason) if reason is not None else None
    cleaned_note = spec.clean_note(note) if note is not None else None
    cleaned_category = spec.clean_category(category) if category is not None else None
    cleaned_severity = spec.clean_severity(severity) if severity is not None else None
    cleaned_review = spec.clean_review_by(review_by) if review_by is not None else None
    cleaned = {
        "category": cleaned_category,
        "severity": cleaned_severity,
        "reason": cleaned_reason,
        "note": cleaned_note,
        "review_by": cleaned_review,
    }
    fields = ("category", "severity", "reason", "note", "review_by")
    return update_fields(
        spec, conn, cleaned_id, cleaned_actor=cleaned_actor, cleaned=cleaned, fields=fields
    )


def release_hold_row(
    conn: Connection,
    *,
    table: str,
    code_field: str,
    hold_id: int,
    cleaned_note: str,
    cleaned_actor: str,
    present: Present,
    row: Callable[[Connection, int], sqlite3.Row],
    audit: AuditRecorder,
) -> dict[str, Any]:
    """Release one hold row, keeping its history; re-releasing is a no-op.

    Schema requirement and caller-field cleaning stay in each
    register, judged before any stored row; only the hold being
    released is judged here, so an orphan hold stays releasable.
    ``table``/``code_field`` are module constants, never caller
    input, so splicing them into SQL is safe.
    """
    with transaction(conn):
        before = present(row(conn, hold_id))
        if before["status"] == "released":
            return {**before, "changed": []}
        released = now_ts()
        conn.execute(
            f"UPDATE {table} SET status = 'released', released_at = ?, "  # noqa: S608
            "released_by = ?, release_note = ?, updated_at = ?, updated_by = ? "
            "WHERE id = ?",
            (released, cleaned_actor, cleaned_note, released, cleaned_actor, hold_id),
        )
        detail = {code_field: before[code_field], "reason": before["reason"]}
        audit(conn, cleaned_actor, "released", f"{before[code_field]}/{hold_id}", detail)
        shown = present(row(conn, hold_id))
    return {**shown, "changed": ["status"]}


def release_hold(
    spec: HoldRegisterHead,
    conn: Connection,
    hold_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Release an active hold, keeping its history.

    Re-releasing is a no-op. Releasing an orphan hold -- one
    whose code the register does not hold -- stays open as the
    repair path, so only the hold being released is judged here.
    """
    spec.require_schema(conn)
    cleaned_id = spec.clean_id(hold_id)
    cleaned_note = spec.clean_note(note, field="release note")
    cleaned_actor = clean_actor(actor)
    return release_hold_row(
        conn,
        table=spec.table,
        code_field=spec.code_field,
        hold_id=cleaned_id,
        cleaned_note=cleaned_note,
        cleaned_actor=cleaned_actor,
        present=spec.present,
        row=lambda row_conn, row_id: row_by_id(spec, row_conn, row_id),
        audit=spec.audit,
    )


class GetHold(Protocol):
    """One hold by id, whatever its status."""

    def __call__(self, conn: Connection, hold_id: int) -> dict[str, Any]: ...


class UpdateHold(Protocol):
    """Reword an active hold; ``None`` keeps a field, empty clears note/review."""

    def __call__(
        self,
        conn: Connection,
        hold_id: int,
        *,
        reason: str | None = None,
        note: str | None = None,
        category: str | None = None,
        severity: str | None = None,
        review_by: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]: ...


class ReleaseHold(Protocol):
    """Release an active hold, keeping its history."""

    def __call__(
        self,
        conn: Connection,
        hold_id: int,
        *,
        note: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class HoldOperations:
    """The spec-bound operations whose signatures name no register code."""

    get_hold: GetHold
    update_hold: UpdateHold
    release_hold: ReleaseHold


def hold_operations(spec: HoldRegister) -> HoldOperations:
    """Bind get/update/release to one register spec.

    These three operations name no register code, so their
    signatures are identical across registers and are spelled
    once here; place, list, and check bind through
    :func:`hold_code_operations`, which rebuilds the signature
    around the register's code parameter name. The bound
    functions keep the real signatures and docstrings, so
    callers and help see the same surface as the explicit
    wrappers they replace.
    """
    core_get, core_update, core_release = get_hold, update_hold, release_hold

    def bound_get_hold(conn: Connection, hold_id: int) -> dict[str, Any]:
        """One hold by id, whatever its status."""
        return core_get(spec, conn, hold_id)

    def bound_update_hold(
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
        return core_update(
            spec,
            conn,
            hold_id,
            reason=reason,
            note=note,
            category=category,
            severity=severity,
            review_by=review_by,
            actor=actor,
        )

    def bound_release_hold(
        conn: Connection,
        hold_id: int,
        *,
        note: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Release an active hold, keeping its history.

        Re-releasing is a no-op. Releasing an orphan hold -- one
        whose code the register does not hold -- stays open as
        the repair path, so only the hold being released is
        judged here.
        """
        return core_release(spec, conn, hold_id, note=note, actor=actor)

    bound_get_hold.__name__ = "get_hold"
    bound_get_hold.__qualname__ = "get_hold"
    bound_update_hold.__name__ = "update_hold"
    bound_update_hold.__qualname__ = "update_hold"
    bound_release_hold.__name__ = "release_hold"
    bound_release_hold.__qualname__ = "release_hold"
    return HoldOperations(
        get_hold=bound_get_hold,
        update_hold=bound_update_hold,
        release_hold=bound_release_hold,
    )
