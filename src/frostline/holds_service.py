"""The shared service core behind the one-active-hold registers.

Chamber, dock door, sensor, and supplier holds are the same
register wearing different wording: place, reword, release,
list, and check one active hold per keyed code, with the keyed
register judged when it exists and every stored row judged
fail-closed before it is shown. The mechanics live here once,
parameterised by a :class:`HoldRegister` spec; each domain
module keeps its own wording, vocabularies, cleaners, and
public signatures by binding the spec once and delegating.

The spec, judgement helpers, get/update/release core, and the
bound-operations factory live in
:mod:`frostline.holds_operations` and are re-exported here, so
callers may import them from either module; this module keeps
place, list, check, and the refusal guard.
"""

from __future__ import annotations

from typing import Any

from frostline.errors import StateError
from frostline.holds_code_operations import CheckHold, ListHolds, PlaceHold, hold_code_operations
from frostline.holds_common import STATUSES
from frostline.holds_operations import AuditRecorder as AuditRecorder  # noqa: PLC0414
from frostline.holds_operations import Cleaner as Cleaner  # noqa: PLC0414
from frostline.holds_operations import Connection as Connection  # noqa: PLC0414
from frostline.holds_operations import GetHold as GetHold  # noqa: PLC0414
from frostline.holds_operations import HoldOperations as HoldOperations  # noqa: PLC0414
from frostline.holds_operations import HoldRegister as HoldRegister  # noqa: PLC0414
from frostline.holds_operations import HoldRegisterHead as HoldRegisterHead  # noqa: PLC0414
from frostline.holds_operations import NoteCleaner as NoteCleaner  # noqa: PLC0414
from frostline.holds_operations import Present as Present  # noqa: PLC0414
from frostline.holds_operations import ReleaseHold as ReleaseHold  # noqa: PLC0414
from frostline.holds_operations import UpdateHold as UpdateHold  # noqa: PLC0414
from frostline.holds_operations import active_hold as active_hold  # noqa: PLC0414
from frostline.holds_operations import get_hold as get_hold  # noqa: PLC0414
from frostline.holds_operations import hold_operations as hold_operations  # noqa: PLC0414
from frostline.holds_operations import hold_register as hold_register  # noqa: PLC0414
from frostline.holds_operations import holds_for as holds_for  # noqa: PLC0414
from frostline.holds_operations import judge_set as judge_set  # noqa: PLC0414
from frostline.holds_operations import judged_holds as judged_holds  # noqa: PLC0414
from frostline.holds_operations import place_head as place_head  # noqa: PLC0414
from frostline.holds_operations import release_hold as release_hold  # noqa: PLC0414
from frostline.holds_operations import release_hold_row as release_hold_row  # noqa: PLC0414
from frostline.holds_operations import require_register as require_register  # noqa: PLC0414
from frostline.holds_operations import row_by_id as row_by_id  # noqa: PLC0414
from frostline.holds_operations import update_fields as update_fields  # noqa: PLC0414
from frostline.holds_operations import update_hold as update_hold  # noqa: PLC0414
from frostline.holidaypack_common import clean_actor
from frostline.validation import require_choice, require_code, require_pagination


def refuse_if_held(spec: HoldRegister, conn: Connection, code: str) -> None:
    """Refuse work for a code under an active hold.

    For enforcing services to call inside their transaction. A
    database from before the hold migration has no table and
    proceeds as before; when the table exists its rows are
    judged fail-closed, so a corrupt stored hold blocks rather
    than vanishing. The code is judged and canonicalised here,
    so a lookalike spelling cannot slip past the register.
    """
    cleaned = require_code(code, field=spec.code_label)
    if not spec.schema_present(conn):
        return
    active = active_hold(spec, conn, cleaned)
    if active is not None:
        raise StateError(
            f"{spec.register_noun} {cleaned} is under a {active['severity']} "
            f"{active['category']} {spec.hold_phrase} since "
            f"{active['created_at']} ({active['reason']}); {spec.refuse_tail}"
        )


def place_hold(
    spec: HoldRegister,
    conn: Connection,
    code: str,
    reason: str,
    *,
    category: str,
    severity: str = "major",
    note: str | None = None,
    review_by: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Place a hold on one code; a second active hold conflicts."""
    spec.require_schema(conn)
    cleaned_code = require_code(code, field=spec.code_label)
    cleaned = {
        "category": spec.clean_category(category),
        "severity": spec.clean_severity(severity),
        "reason": spec.clean_reason(reason),
        "note": spec.clean_note(note),
        "review_by": spec.clean_review_by(review_by),
    }
    cleaned_actor = clean_actor(actor)
    return place_head(spec, conn, cleaned_code, cleaned, cleaned_actor)


def list_holds(
    spec: HoldRegister,
    conn: Connection,
    *,
    code: str | None = None,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Holds newest first, filtered; filters judged before stored rows."""
    spec.require_schema(conn)
    require_pagination(limit, offset)
    cleaned_code = require_code(code, field=spec.code_label) if code is not None else None
    cleaned_status = (
        require_choice(status, STATUSES, field=spec.status_label) if status is not None else None
    )
    cleaned_category = spec.clean_category(category) if category is not None else None
    cleaned_severity = spec.clean_severity(severity) if severity is not None else None
    shown = judged_holds(spec, conn)
    kept = [
        hold
        for hold in shown
        if (cleaned_code is None or hold[spec.code_field] == cleaned_code)
        and (cleaned_status is None or hold["status"] == cleaned_status)
        and (cleaned_category is None or hold["category"] == cleaned_category)
        and (cleaned_severity is None or hold["severity"] == cleaned_severity)
    ]
    return kept[offset : offset + limit]


def check_hold(spec: HoldRegister, conn: Connection, code: str) -> dict[str, Any]:
    """Is the code under a hold right now, and under which hold?"""
    spec.require_schema(conn)
    cleaned = require_code(code, field=spec.code_label)
    require_register(spec, conn, cleaned, for_write=False)
    active = active_hold(spec, conn, cleaned)
    return {spec.code_field: cleaned, "on_hold": active is not None, "hold": active}


def bind_hold_operations(
    spec: HoldRegister,
    *,
    code_param: str,
    check_name: str,
    default_category: str,
) -> tuple[GetHold, UpdateHold, ReleaseHold, PlaceHold, ListHolds, CheckHold]:
    """Bind all six public operations to one register spec.

    Returns ``(get, update, release, place, list, check)`` for
    the register module to unpack as its public surface. Get,
    update, and release name no register code; place, list, and
    check rebuild their signatures around ``code_param`` and the
    register's category default.
    """
    plain = hold_operations(spec)
    coded = hold_code_operations(
        spec,
        code_param=code_param,
        check_name=check_name,
        default_category=default_category,
        place=place_hold,
        list_=list_holds,
        check=check_hold,
    )
    return (
        plain.get_hold,
        plain.update_hold,
        plain.release_hold,
        coded.place_hold,
        coded.list_holds,
        coded.check_hold,
    )
